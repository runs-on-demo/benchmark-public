"""Compare the existing sustained test with the same file on plain ext4.

Files only. The NVMe device is queried for read-only EC2 performance stats.
"""
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time

spec = importlib.util.spec_from_file_location("hw", Path(__file__).with_name("hw-bench.py"))
hw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hw)


def text(*args):
    return subprocess.check_output(args, text=True, timeout=15).strip()


def identify(native):
    mount = hw.mount_of(native)
    backing = hw.disk_backing(hw.WORKSPACE)
    target = backing.get("upper") or backing["mount"]
    assert mount["target"] == "/mnt/ephemeral" and mount["fstype"] == "ext4"
    assert target["source"] == mount["source"] and not backing["ram"]
    parents = set(text("lsblk", "-rns", "-o", "KNAME", mount["source"]).splitlines())
    devices = json.loads(text("lsblk", "-Jd", "-o", "KNAME,MODEL,SIZE", "-b"))["blockdevices"]
    drive, = [d for d in devices if d["model"] and d["model"].strip() == "Amazon EC2 NVMe Instance Storage"]
    assert drive["kname"] in parents, (drive["kname"], parents)
    return drive, mount["source"], backing["mount"]["fstype"]


def counters(device):
    # EC2 Nitro instance store. Older nvme-cli versions name the *instance*
    # counters with an ebs_ infix, even on an instance store namespace.
    try:
        raw = json.loads(text("sudo", "nvme", "amzn", "stats", device, "-o", "json"))
        for base in ("instance_store_volume", "ec2_instance", "ec2_instance_ebs"):
            key = base + "_performance_exceeded_"
            if key + "tp" in raw:
                return dict(readBytes=int(raw["total_read_bytes"]), writeBytes=int(raw["total_write_bytes"]),
                            iopsUs=int(raw[key + "iops"]), throughputUs=int(raw[key + "tp"]))
    except (subprocess.CalledProcessError, KeyError, ValueError):
        pass
    # The same Amazon stats page for distributions lacking the amzn plugin.
    # Layout: linux-nvme/nvme-cli, plugins/amzn/amzn-nvme.c, local storage.
    nsid = (Path("/sys/class/block") / Path(device).name / "nsid").read_text().strip()
    buf = subprocess.check_output(["sudo", "nvme", "get-log", device, "--log-id=0xd0",
                                   "--namespace-id=" + nsid, "--log-len=8192", "--raw-binary"], timeout=15)
    values = struct.unpack_from("<II10Q", buf)
    if values[0] != 0xEC2C0D7E:
        raise ValueError("No Amazon instance store counters")
    return dict(readBytes=values[4], writeBytes=values[5], iopsUs=values[10], throughputUs=values[11])


def control(name):
    kind, block, jobs, depth = {
        "limited": ("write", "1M", 1, 1),
        "parallel": ("write", "128k", 4, 16),
        "random": ("randwrite", "4k", 4, 32),
    }[name]
    # Reuse the completed regular file. Separate the four 1 GiB regions.
    cmd = ["fio", "--name=" + name, "--directory=" + str(hw.FIO_DIR), "--filename=sustained.bin",
           "--allow_file_create=0", "--direct=1", "--ioengine=libaio", "--rw=" + kind,
           "--bs=" + block, "--numjobs=" + str(jobs), "--iodepth=" + str(depth), "--size=1G",
           "--offset_increment=1G", "--time_based", "--runtime=16", "--group_reporting=1",
           "--output-format=json", "--end_fsync=1"]
    if name == "limited":
        cmd.append("--rate=64M")
    job = json.loads(subprocess.check_output(cmd, timeout=75))["jobs"][0]
    assert not job["error"]
    write = job["write"]
    # For grouped jobs, job_runtime sums the worker durations. Use fio's
    # aggregate write bandwidth and the longest worker's write time.
    return dict(writtenBytes=write["io_bytes"], seconds=write["runtime"] / 1000,
                MiBps=round(write["bw_bytes"] / 2**20, 1), iops=round(write["iops"]))


def measure(report, path, mode, action):
    drive = report["drive"]["kname"]
    device = "/dev/" + drive
    field = 2 if mode == "read" else 6
    stat = Path("/sys/class/block") / drive / "stat"
    rates = []
    end = threading.Event()

    def sectors():
        return int(stat.read_text().split()[field])

    def sample():
        start, prev = time.monotonic(), sectors()
        while not end.wait(1):
            t, total = time.monotonic(), sectors()
            rates.append(round((total - prev) / 2048 / (t - start), 1))
            start, prev = t, total

    def snapshot():
        try:
            return counters(device)
        except Exception as exc:
            print("Counter unavailable:", exc, flush=True)
            return None

    # AWS samples at most once per second. Keep successive snapshots apart.
    time.sleep(1.25)
    before = snapshot()
    worker = threading.Thread(target=sample)
    worker.start()
    start = time.monotonic()
    try:
        data = action()
    finally:
        wall = time.monotonic() - start
        end.set()
        worker.join()
    after = snapshot()
    result = dict(path=path, test=mode, **data, wallSeconds=round(wall, 3), before=before, after=after)
    if before and after:
        delta = {k: after[k] - before[k] for k in before}
        result["delta"] = delta
    if len(rates) > 4:
        result["deviceMedianMiBps"] = statistics.median(rates[2:-2])
    print("MEASUREMENT", json.dumps(result), flush=True)
    report["measurements"].append(dict(result, deviceMiBps=rates))
    Path(sys.argv[2]).write_text(json.dumps(report, indent=2) + "\n")
    if data.get("skipped"):
        raise RuntimeError(data["skipped"])


def main(native):
    instance = os.environ["RUNS_ON_INSTANCE_TYPE"]
    assert instance == os.environ["EXPECT_TYPE"] and instance in ("i8g.xlarge", "i8ge.xlarge")
    drive, source, fs = identify(native)
    memory = hw.runner_memory_bytes(hw.mem_total_bytes())
    assert memory > 0 and hw.nproc() == 4
    target = math.ceil(1.5 * memory / hw.GIB)
    report = dict(instance=instance, vcpus=hw.nproc(), drive=drive, source=source, workspaceFs=fs,
                  memoryBytes=memory, fileGiB=target, measurements=[])
    print("SETUP", json.dumps(report), flush=True)
    for name, folder in (("workspace", hw.WORKSPACE), ("ext4", native)):
        assert shutil.disk_usage(folder).free >= (target + hw.SUSTAINED_HEADROOM_GIB) * hw.GIB
        with tempfile.TemporaryDirectory(dir=folder, prefix="diag-") as tmp:
            hw.FIO_DIR = Path(tmp)
            for direction in ("write", "read"):
                measure(report, name, direction, lambda: hw.sustained_pass(direction, target * hw.GIB))
            if name == "workspace":
                # Keep the small I/O checks separate from the whole-file measurements.
                report["smallIO"] = {}
                for test in hw.FIO_TESTS:
                    if test[0] in ("randReadQd1", "syncWrite"):
                        report["smallIO"][test[0]] = hw.fio(*test)
                print("SMALL_IO", json.dumps(report["smallIO"]), flush=True)
                Path(sys.argv[2]).write_text(json.dumps(report, indent=2) + "\n")
            if name == "ext4":
                for mode in ("limited", "parallel", "random"):
                    measure(report, name, mode, lambda: control(mode))


if __name__ == "__main__":
    main(Path(sys.argv[1]))

