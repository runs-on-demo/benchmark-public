#!/usr/bin/env bash
# Experiment: "write-back" disk mode, an alternative to extras=tmpfs that keeps
# the job's writes in RAM as long as they fit, then spills them to the EBS
# volume instead of failing with "No space left on device".
# - page cache: let dirty pages build up to most of RAM, never flush on age;
# - ext4 root: journal commit every 10 min, no write barriers, no atime;
# - dpkg: no fsync per package (apt is a big fsync source on CI).
set -euo pipefail
echo "before: $(sysctl -n vm.dirty_background_ratio vm.dirty_ratio vm.dirty_expire_centisecs vm.dirty_writeback_centisecs | xargs)"
findmnt -no SOURCE,FSTYPE,OPTIONS /
sudo sysctl -q -w vm.dirty_background_ratio=50 vm.dirty_ratio=80 \
  vm.dirty_expire_centisecs=360000 vm.dirty_writeback_centisecs=6000
if [ "$(findmnt -no FSTYPE /)" = ext4 ]; then
  sudo mount -o remount,commit=600,barrier=0,noatime /
fi
echo force-unsafe-io | sudo tee /etc/dpkg/dpkg.cfg.d/zz-unsafe-io >/dev/null
echo "after: $(sysctl -n vm.dirty_background_ratio vm.dirty_ratio vm.dirty_expire_centisecs vm.dirty_writeback_centisecs | xargs)"
findmnt -no SOURCE,FSTYPE,OPTIONS /
free -g | head -2
