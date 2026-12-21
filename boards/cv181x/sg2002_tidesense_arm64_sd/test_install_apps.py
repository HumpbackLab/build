#!/usr/bin/env python3
"""Check image application installation and SDK build ordering without compiling."""

import hashlib
import crypt
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from install_apps import PACKAGES, SCHUR_PACKAGE, VIO_PACKAGES, packages_for_backend, install_apps


REPO = Path(__file__).resolve().parents[4]


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for package, names in PACKAGES.items():
            for name in names:
                path = self.root / package / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("test application\n")
                path.chmod(0o755)
        schur = self.root / SCHUR_PACKAGE
        (schur / "BUILD-INFO").write_text(
            "SCHUR_WITH_MICRO_ROS=ON\nIMU_INPUT_DOMAIN=raw_si\nIMU_INTRINSICS=single_stage\n")
        (schur / "schurvins.yaml").write_text((REPO / "scripts/schurvins/tidesense.yaml").read_text())
        self.checksums()

    def checksums(self):
        schur = self.root / SCHUR_PACKAGE
        (schur / "SHA256SUMS").write_text("".join(
            f"{hashlib.sha256((schur / name).read_bytes()).hexdigest()}  {name}\n"
            for name in ("bin/schurvins_stereo", "run.sh", "schurvins.yaml")))

    def stage(self):
        install_apps(self.root, self.root / "data", self.root / "rootfs", "micro-ros")

    def test_packages_and_perf_installed_and_stale_files_removed(self):
        self.stage()
        stale = self.root / "data" / SCHUR_PACKAGE / "obsolete"
        stale.touch()
        user_data = self.root / "data/dataset-example"
        user_data.mkdir()
        self.stage()
        self.assertFalse(stale.exists())
        self.assertTrue(user_data.is_dir())
        for package, names in PACKAGES.items():
            for name in names:
                self.assertEqual((self.root / package / name).read_bytes(),
                                 (self.root / "data" / package / name).read_bytes())
        self.assertEqual((self.root / "perf/perf").read_bytes(),
                         (self.root / "rootfs/usr/bin/perf").read_bytes())
        for name in ("S77rndis", "S99z_tidesense_startup"):
            startup = self.root / "rootfs/etc/init.d" / name
            self.assertEqual(startup.stat().st_mode & 0o777, 0o755)
        launcher = self.root / "rootfs/usr/bin/start-vio.sh"
        self.assertEqual(launcher.stat().st_mode & 0o777, 0o755)

    def test_defer_rndis_for_uvc_event_profiles(self):
        self.stage()
        script = (self.root / "rootfs/etc/init.d/S77rndis").read_text()
        # Exercise the installed decision without loading modules or touching USB.
        decision = script[script.index('if [ -x "$uvc" ]'):script.index("    /etc/run_usb.sh start")]
        marker = self.root / "deferred"
        decision = decision.replace("/run/tidesense-uvc-deferred", str(marker))
        uvc = self.root / "data/tidesense-uvc/run.sh"
        uvc.write_text('#!/bin/sh\n[ "$1" = boot-capable ] && [ "$2" = "$expected" ]\n')
        startup = self.root / "settings"
        for program, profile, deferred in (("uvc", "events50", True), ("uvc", "events210", True),
                                            ("uvc", "400p50-ae-lock", True), ("uvc", "400p210", False),
                                            ("none", "events210", False)):
            with self.subTest(program=program, profile=profile):
                marker.unlink(missing_ok=True)
                payload = json.dumps(dict(program=program, uvc_profile=profile), separators=(",", ":"))
                startup.write_text(f"#!/bin/sh\necho '{payload}'\n")
                startup.chmod(0o755)
                args = ["sh", "-c", 'uvc=$1; startup=$2; ' + decision, "sh", uvc, startup]
                subprocess.run(args, check=True, env={"expected": profile})
                self.assertEqual(marker.exists(), deferred)
                marker.unlink(missing_ok=True)
                subprocess.run(args, check=True, env={"expected": "unsupported"})
                self.assertFalse(marker.exists())

    def test_startup_defaults_and_sensor_sync_profiles(self):
        self.stage()
        data = self.root / "data"
        run = self.root / "run"
        source = self.root / "rootfs/etc/init.d/S99z_tidesense_startup"
        startup = self.root / "startup"
        startup.write_text(source.read_text().replace("/mnt/data/", f"{data}/").replace("/run/tidesense-", f"{run}/tidesense-"))
        uvc = data / "tidesense-uvc/run.sh"
        uvc.write_text('#!/bin/sh\nprintf "%s %s %s\\n" "$TIDESENSE_UVC_SENSOR_SYNC" "$1" "$2"\n')

        def invoke(*args):
            return subprocess.check_output(["sh", str(startup), *args], text=True).strip()

        default = json.loads(invoke("settings"))
        self.assertEqual(default, dict(program="uvc", uvc_profile="400p40", vio_output="pose", uvc_state="stopped"))
        self.assertEqual(invoke("start"), "1 start 400p40")
        for profile in ("800p60", "400p40", "480p180", "400p210", "events50", "events210",
                        "400p50-ae", "400p50-ae-lock"):
            with self.subTest(profile=profile):
                invoke("configure", "uvc", profile)
                self.assertEqual(json.loads(invoke("settings"))["uvc_profile"], profile)
                self.assertEqual(invoke("start"), f"1 start {profile}")
        invoke("configure", "uvc", "400p50-lock", "pose", "192.168.123.99", "192.168.123.2", "0")
        self.assertEqual(invoke("start"), "1 start 400p50-ae")
        invoke("configure", "none", "400p40", "pose_images", "192.168.123.99", "192.168.123.2", "0")
        self.assertEqual(invoke("start"), "")
        bad = subprocess.run(["sh", str(startup), "configure", "uvc", "bad", "pose",
                              "192.168.123.99", "192.168.123.2", "0"], capture_output=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertEqual(json.loads(invoke("settings"))["program"], "none")

    def test_installs_root_password_for_repacked_image(self):
        shadow = self.root / "rootfs/etc/shadow"
        shadow.parent.mkdir(parents=True)
        shadow.write_text("root:old-password-hash:18003:0:99999:7:::\n")
        self.stage()
        root_hash = shadow.read_text().splitlines()[0].split(":")[1]
        self.assertEqual(crypt.crypt("tidesense", root_hash), root_hash)
        self.assertNotEqual(crypt.crypt("cvitek", root_hash), root_hash)
        self.assertEqual(shadow.stat().st_mode & 0o777, 0o600)

    def test_missing_recorder_fails_before_changing_data(self):
        (self.root / "tidesense-dataset/bin/tidesense_record").unlink()
        with self.assertRaises(FileNotFoundError):
            self.stage()
        self.assertFalse((self.root / "data").exists())

    def test_rejects_non_micro_ros_build(self):
        (self.root / SCHUR_PACKAGE / "BUILD-INFO").write_text("SCHUR_WITH_MICRO_ROS=OFF\n")
        with self.assertRaisesRegex(ValueError, "SCHUR_WITH_MICRO_ROS=ON"):
            self.stage()

    def test_rejects_modified_calibration(self):
        with (self.root / SCHUR_PACKAGE / "schurvins.yaml").open("a") as stream:
            stream.write("# changed after packaging\n")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            self.stage()

    def test_rejects_legacy_imu_domain(self):
        path = self.root / SCHUR_PACKAGE / "schurvins.yaml"
        config = yaml.safe_load(path.read_text())
        del config["imu_params"]["input_domain"]
        path.write_text(yaml.safe_dump(config))
        self.checksums()
        with self.assertRaisesRegex(ValueError, "raw_si"):
            self.stage()

    def native_package(self):
        source = self.root / SCHUR_PACKAGE
        target = self.root / VIO_PACKAGES["native-dds"]
        shutil.copytree(source, target)
        for name in packages_for_backend("native-dds")[target.name]:
            path = target / name
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("native runtime\n")
                path.chmod(0o755)
        (target / "BUILD-INFO").write_text("SCHUR_ROS_BACKEND=native-dds\nSCHUR_WITH_MICRO_ROS=OFF\nIMU_INPUT_DOMAIN=raw_si\nIMU_INTRINSICS=single_stage\n")
        paths = [p for p in target.rglob("*") if p.is_file() and p.name != "SHA256SUMS"]
        (target / "SHA256SUMS").write_text("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(target)}\n" for p in paths))
        return target

    def test_native_package_selected_without_micro_package(self):
        target = self.native_package()
        shutil.rmtree(self.root / SCHUR_PACKAGE)
        install_apps(self.root, self.root / "data", self.root / "rootfs")
        self.assertTrue((self.root / "data" / target.name / "lib/librcl.so").is_file())
        self.assertFalse((self.root / "data" / SCHUR_PACKAGE).exists())

    def test_native_runtime_corruption_rejected_before_copying(self):
        target = self.native_package()
        (target / "lib/librcl.so").write_text("modified")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            install_apps(self.root, self.root / "data", self.root / "rootfs", "native-dds")
        self.assertFalse((self.root / "data").exists())

    def test_native_runtime_missing_rejected_before_copying(self):
        target = self.native_package()
        (target / "lib/libddsc.so.0").unlink()
        with self.assertRaises(FileNotFoundError):
            install_apps(self.root, self.root / "data", self.root / "rootfs", "native-dds")
        self.assertFalse((self.root / "data").exists())


class BuildOrderTests(unittest.TestCase):
    def test_application_build_defaults_to_native_dds_and_orders_dependencies(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ("schurvins", "schurvins/micro_ros", "dataset", "uvc", "depth", "vio-depth", "perf"):
                path = root / "scripts" / name / "build.sh"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f'#!/bin/sh\necho "{name}:$SCHUR_ROS_BACKEND"\n')
                path.chmod(0o755)
            script = ('source build/envsetup_soc.sh >/dev/null\n'
                      f'TOP_DIR={temp}\nOUTPUT_DIR={temp}/install\n'
                      'PROJECT_FULLNAME=sg2002_tidesense_arm64_sd\n'
                      'python3() { echo install; }\nbuild_tidesense_apps\n')
            result = subprocess.run(["bash", "-c", script], cwd=REPO, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), [f"{name}:native-dds" for name in
                ("schurvins", "schurvins/micro_ros", "dataset", "uvc", "depth", "vio-depth", "perf")] + ["install"])

    def test_native_backend_forwarded_to_vio_and_image_installer(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ("schurvins", "dataset", "uvc", "depth", "vio-depth", "perf", "schurvins/micro_ros"):
                path = root / "scripts" / name / "build.sh"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f'#!/bin/sh\necho "{name}:$SCHUR_ROS_BACKEND"\n')
                path.chmod(0o755)
            script = ('source build/envsetup_soc.sh >/dev/null\n'
                      f'TOP_DIR={temp}\nOUTPUT_DIR={temp}/install\n'
                      'PROJECT_FULLNAME=sg2002_tidesense_arm64_sd\n'
                      'SCHUR_ROS_BACKEND=native-dds\n'
                      'python3() { echo "install:$*"; }\nbuild_tidesense_apps\n')
            result = subprocess.run(["bash", "-c", script], cwd=REPO, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            lines = result.stdout.splitlines()
            self.assertEqual(lines[0], "schurvins:native-dds")
            self.assertEqual(lines[1], "schurvins/micro_ros:native-dds")
            self.assertTrue(lines[-1].endswith("--ros-backend native-dds"))

    def run_build(self, project="sg2002_tidesense_arm64_sd", failure=0):
        steps = ("build_uboot build_kernel build_ramboot build_osdrv build_3rd_party "
                 "build_middleware build_cvi_rtsp build_tpu_sdk build_pqtool_server "
                 "pack_cfg pack_rootfs pack_data pack_system copy_tools pack_upgrade").split()
        script = 'source build/envsetup_soc.sh >/dev/null\n'
        for name in steps:
            script += f'{name}() {{ echo {name}; }}\n'
        script += f'build_tidesense_apps() {{ echo apps; return {failure}; }}\n'
        script += 'python3() { echo image; }\n'
        script += f'PROJECT_FULLNAME={project}\nBOARD=test\nTPU_REL=0\nbuild_all\n'
        return subprocess.run(["bash", "-c", script], cwd=REPO, text=True, capture_output=True)

    def test_apps_before_both_partitions_and_image_last(self):
        result = self.run_build()
        self.assertEqual(result.returncode, 0, result.stderr)
        steps = result.stdout.splitlines()
        self.assertLess(steps.index("apps"), steps.index("pack_rootfs"))
        self.assertLess(steps.index("apps"), steps.index("pack_data"))
        self.assertEqual(steps[-1], "image")

    def test_failed_application_build_stops_packaging(self):
        result = self.run_build(failure=23)
        self.assertEqual(result.returncode, 23)
        self.assertNotIn("pack_rootfs", result.stdout)
        self.assertNotIn("image", result.stdout)

    def test_other_boards_do_not_build_tidesense_apps(self):
        result = self.run_build(project="sg2002_wevb_arm64_sd")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("apps", result.stdout)
        self.assertNotIn("image", result.stdout)


if __name__ == "__main__":
    unittest.main()
