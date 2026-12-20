import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import unittest
from xml.etree import ElementTree


class VioOutputsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = self.root = Path(temp.name)
        sources = Path(__file__).parent / "rootfs_script"
        self.startup = root / "S99z_tidesense_startup"
        (root / "printk").write_text("3\n")
        (root / "igmp").touch()
        for name in (self.startup.name, "start-vio.sh"):
            script = root / name
            script.write_text((sources / name).read_text()
                              .replace("/mnt/data/", f"{root}/data/")
                              .replace("/run/tide", f"{root}/tide")
                              .replace("/proc/sys/kernel/printk", f"{root}/printk")
                              .replace("/proc/net/igmp", f"{root}/igmp")
                              .replace("/usr/bin/start-vio.sh", f"{root}/start-vio.sh"))
            script.chmod(0o755)
        vio = root / "data/schurvins-gcc11-native-dds"
        (vio / "bin").mkdir(parents=True)
        (vio / "schurvins.yaml").touch()
        self.runner = vio / "run.sh"
        self.runner.write_text("""#!/bin/sh
if [ "$1" = --help ]; then echo SCHUR_MAVLINK_CONFIG SCHUR_JPEG_QUALITY; exit; fi
exec "$(dirname "$0")/bin/schurvins_stereo" "$@"
""")
        self.runner.chmod(0o755)
        binary = vio / "bin/schurvins_stereo"
        binary.write_text("""#!/bin/sh
echo "$SCHUR_ROS ${SCHUR_JPEG_QUALITY:-0} ${CYCLONEDDS_URI:+dds}"
cat "$SCHUR_MAVLINK_CONFIG"
echo "$4"
sleep 15
""")
        binary.chmod(0o755)
        self.directory = root / "data/tide-configurator"
        self.directory.mkdir()

    def command(self, *args, **env):
        return subprocess.check_output([self.startup, *args], text=True, stderr=subprocess.PIPE,
                                       env={"PATH": "/bin:/usr/bin", **env}, timeout=8)

    def launch(self, action, **environment):
        result = self.command(action, **environment)
        pid = int(result.split()[1])
        try:
            env, config, poses = (self.directory / "vio/vio.log").read_text().splitlines()
            self.assertEqual(poses, "/dev/null" if action == "start" else str(self.directory / "vio/poses.csv"))
            return env.strip(), config
        finally:
            os.killpg(pid, signal.SIGTERM)

    def test_both_starts_use_saved_settings(self):
        standalone = self.directory / "mavlink.yaml"
        standalone.write_text("enabled: true\n")
        mav = dict(enabled=True, baud=460800, system_id=3, mount_rpy_deg=[0, -90, 0])
        for mode, expected in (("pose_images", "1 65 dds"), ("pose", "1 0 dds"), ("off", "0 0")):
            for serial in (True, False):
                with self.subTest(mode=mode, serial=serial):
                    self.command("configure", "none", "400p40")
                    config = json.dumps(mav) if serial else ""
                    saved = self.command("configure-vio", mode, "192.168.123.99", "192.168.123.2", "7", "65", config)
                    self.assertEqual(self.command("settings"), saved)
                    self.assertEqual(json.loads(saved)["program"], "none")
                    manual = self.launch("start-vio")
                    self.assertEqual(manual, (expected, config or "enabled: false"))
                    boot = json.loads(self.command("configure", "vio", "400p40"))
                    self.assertEqual(boot["vio_output"], mode)
                    self.assertEqual(boot.get("mavlink"), mav if serial else None)
                    self.assertEqual(self.launch("start"), manual)
                    self.assertEqual(standalone.read_text(), "enabled: true\n")

    def test_usb_discovery_ignores_saved_addresses_on_both_starts(self):
        self.command("configure", "vio", "400p40", "pose", "192.168.42.99", "192.168.42.5", "7")
        path = self.directory / "vio/cyclonedds.xml"
        for action in ("start-vio", "start"):
            self.launch(action)
            xml = ElementTree.parse(path)
            self.assertEqual(xml.find(".//NetworkInterface").attrib, {"name": "usb0"})
            self.assertEqual(xml.findtext(".//AllowMulticast"), "spdp")
            self.assertEqual(xml.findtext(".//DontRoute"), "true")
            self.assertIsNone(xml.find(".//Peers"))
            path.unlink()
        self.assertEqual(self.launch("start-vio", CYCLONEDDS_URI="file:///custom.xml")[0], "1 0 dds")
        self.assertFalse(path.exists())

    def test_legacy_config_and_invalid_updates(self):
        (self.root / "igmp").unlink()
        self.command("configure", "vio", "400p40", "pose_images", "192.168.123.99", "192.168.123.2", "0")
        self.assertEqual(self.launch("start-vio"), ("1 49 dds", "enabled: false"))
        xml = ElementTree.parse(self.directory / "vio/cyclonedds.xml")
        self.assertEqual(xml.findtext(".//AllowMulticast"), "false")
        self.assertEqual(xml.findtext(".//DontRoute"), "false")
        self.assertEqual(xml.find(".//Peer").get("Address"), "192.168.123.2")
        self.runner.write_text("#!/bin/sh\nexit 0\n")
        before = self.command("settings")
        for quality, config in (("49", '{"enabled":true}'), ("50", "")):
            with self.assertRaises(subprocess.CalledProcessError):
                self.command("configure-vio", "off", "127.0.0.1", "127.0.0.1", "0", quality, config)
            self.assertEqual(self.command("settings"), before)
