#!/bin/bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# PID 1 init for the one-shot QEMU rootfs-assembly VM (T-M2-18, ADR-0006).
set -u

export PATH=/opt/raphael/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PYTHONPATH=/opt/raphael/pylib
export LC_ALL=C
export TZ=UTC

mkdir -p /proc /sys /dev /run /tmp /workspace /mnt/ipsw
mount -t proc proc /proc
mount -t sysfs sys /sys
mount -t devtmpfs dev /dev 2>/dev/null || true
mount -t tmpfs -o mode=1777 tmpfs /tmp 2>/dev/null || true

for module_name in nls_utf8 hfsplus netfs 9pnet 9p 9pnet_virtio; do
    /bin/busybox insmod "/opt/raphael/toolchain/modules/${module_name}.ko" || {
        echo "raphael-init: failed to load module ${module_name}"
        echo "RAPHAEL_VM_FAIL module=${module_name}"
        /bin/busybox poweroff -f
        exit 1
    }
done

mount -t 9p -o trans=virtio,version=9p2000.L,msize=262144,access=any workspace /workspace || {
    echo "RAPHAEL_VM_FAIL workspace-mount"
    /bin/busybox poweroff -f
    exit 1
}
mount -t 9p -o trans=virtio,version=9p2000.L,msize=262144,ro,access=any ipsw /mnt/ipsw || {
    echo "RAPHAEL_VM_FAIL ipsw-mount"
    /bin/busybox poweroff -f
    exit 1
}

if [ ! -f /workspace/vm-job.json ] || [ ! -f /workspace/scripts/guest_assemble.py ]; then
    echo "RAPHAEL_VM_FAIL missing-job-or-scripts"
    /bin/busybox poweroff -f
    exit 1
fi

rc=0
python3 /workspace/scripts/guest_assemble.py --job /workspace/vm-job.json || rc=$?
if [ "$rc" -eq 0 ]; then
    echo "RAPHAEL_VM_OK"
else
    echo "RAPHAEL_VM_FAIL rc=${rc}"
fi
sync
/bin/busybox poweroff -f
exit "$rc"
