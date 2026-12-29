# SPDX-License-Identifier: BSD-2-Clause-Patent
# Controlled one-shot VM/initramfs toolchain for T-M2-18 rootfs assembly.
# Base image digest pinned to the locally verified ubuntu:24.04 image
# (docs/HOST-SETUP.md); apt packages pinned in pins/tooling.toml [rootfs_toolchain].
ARG BASE_IMAGE=ubuntu@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09
FROM ${BASE_IMAGE} AS builder

ENV DEBIAN_FRONTEND=noninteractive
ARG APFS_FUSE_COMMIT=66b86bd525e8cb90f9012543be89b1f092b75cf3
ARG APFS_FUSE_SHA256=e78e71e87d8ba182822ec34233189141b8816c9a3f700c9a22f6dc1480afee51
ARG LZFSE_COMMIT=e634ca58b4821d9f3d560cdc6df5dec02ffc93fd
ARG LZFSE_SHA256=ca98aa6644d44500e3315858daa747ce15bd06d49e3edb12a5458e5525e8ebdb
ARG LZFSE_PY_URL=https://files.pythonhosted.org/packages/bf/96/b3ec0dfc3cd408e3bdd2f28f1bf12cd14bbfac35e25adabe88acabf64e87/lzfse-0.4.2.post1.tar.gz
ARG LZFSE_PY_SHA256=4120481728af8a1d12e73b59173ccf1941896bf2fb593b7758aec99e60a16ced
ARG BUILD_PROXY=

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl build-essential cmake \
        libfuse3-dev zlib1g-dev libbz2-dev \
        python3 python3-pip python3-dev python3-setuptools python3-wheel \
    && rm -rf /var/lib/apt/lists/*

RUN set -eux; \
    if [ -n "${BUILD_PROXY}" ]; then export https_proxy="${BUILD_PROXY}" http_proxy="${BUILD_PROXY}"; fi; \
    mkdir -p /build /opt/raphael/bin /opt/raphael/pylib; \
    cd /build; \
    curl -fsSL -o apfs-fuse.tar.gz "https://codeload.github.com/sgan81/apfs-fuse/tar.gz/${APFS_FUSE_COMMIT}"; \
    echo "${APFS_FUSE_SHA256}  apfs-fuse.tar.gz" | sha256sum -c -; \
    curl -fsSL -o lzfse.tar.gz "https://codeload.github.com/lzfse/lzfse/tar.gz/${LZFSE_COMMIT}"; \
    echo "${LZFSE_SHA256}  lzfse.tar.gz" | sha256sum -c -; \
    tar -xzf apfs-fuse.tar.gz; \
    tar -xzf lzfse.tar.gz; \
    mkdir -p "apfs-fuse-${APFS_FUSE_COMMIT}/3rdparty/lzfse"; \
    cp -a "lzfse-${LZFSE_COMMIT}/." "apfs-fuse-${APFS_FUSE_COMMIT}/3rdparty/lzfse/"; \
    cmake -S "apfs-fuse-${APFS_FUSE_COMMIT}" -B build-apfs -DCMAKE_BUILD_TYPE=Release -DUSE_FUSE3=ON; \
    cmake --build build-apfs -j"$(nproc)"; \
    install -m 0755 build-apfs/apfs-fuse /opt/raphael/bin/apfs-fuse; \
    curl -fsSL -o /tmp/lzfse-py.tar.gz "${LZFSE_PY_URL}"; \
    echo "${LZFSE_PY_SHA256}  /tmp/lzfse-py.tar.gz" | sha256sum -c -; \
    python3 -m pip install --no-index --no-build-isolation --target /opt/raphael/pylib /tmp/lzfse-py.tar.gz; \
    rm -rf /build /tmp/lzfse-py.tar.gz /root/.cache

FROM ${BASE_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive
ARG LDID_URL=https://github.com/ProcursusTeam/ldid/releases/download/v2.1.5-procursus8/ldid_linux_x86_64
ARG LDID_SHA256=d7d8c8b06ec913b2778e3e2e0306b5383e83fafe994a3f8acf25f4a525e2a9e9
ARG KERNEL_IMAGE_PKG=linux-image-6.8.0-155-generic=6.8.0-155.155
ARG KERNEL_MODULES_PKG=linux-modules-6.8.0-155-generic=6.8.0-155.155
ARG KERNEL_MODULES_EXTRA_PKG=linux-modules-extra-6.8.0-155-generic=6.8.0-155.155
ARG BUILD_PROXY=

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bash=5.2.21-2ubuntu4 \
        coreutils=9.4-3ubuntu6.3 \
        util-linux=2.39.3-9ubuntu6.7 \
        tar=1.35+dfsg-3ubuntu0.5 \
        gzip=1.12-1ubuntu3.2 \
        zstd=1.5.5+dfsg2-2ubuntu0.1 \
        unzip=6.0-28ubuntu4.1 \
        hfsprogs=540.1.linux3-5build3 \
        python3=3.12.3-0ubuntu2.1 \
        python3-cryptography=41.0.7-4ubuntu0.4 \
        fuse3=3.14.0-5build1 \
        libfuse3-3=3.14.0-5build1 \
        zlib1g=1:1.3.dfsg-3.1ubuntu2.3 \
        libbz2-1.0=1.0.8-5.1ubuntu0.1 \
        libattr1=1:2.5.2-1ubuntu0.1 \
        libstdc++6=14.2.0-4ubuntu2~24.04.2 \
        libgcc-s1=14.2.0-4ubuntu2~24.04.2 \
        e2fsprogs=1.47.0-2.4~exp1ubuntu4.1 \
        busybox-static=1:1.36.1-6ubuntu3.1 \
        ca-certificates=20261130ubuntu0.24.04.1 \
        curl=8.5.0-2ubuntu10.18 \
        cpio=2.15+dfsg-1ubuntu2.1 \
    && mkdir -p /tmp/kernel /opt/raphael/bin /opt/raphael/toolchain/modules \
    && cd /tmp/kernel \
    && apt-get download \
        "${KERNEL_IMAGE_PKG}" "${KERNEL_MODULES_PKG}" "${KERNEL_MODULES_EXTRA_PKG}" \
    && for f in *.deb; do dpkg-deb -x "$f" root; done \
    && install -m 0644 root/boot/vmlinuz-6.8.0-155-generic /opt/raphael/toolchain/vmlinuz \
    && for m in \
        kernel/fs/nls/nls_utf8.ko.zst \
        kernel/fs/hfsplus/hfsplus.ko.zst \
        kernel/fs/9p/9p.ko.zst \
        kernel/net/9p/9pnet.ko.zst \
        kernel/net/9p/9pnet_virtio.ko.zst \
        kernel/fs/netfs/netfs.ko.zst; do \
        zstd -d -q -c "root/lib/modules/6.8.0-155-generic/${m}" \
            > "/opt/raphael/toolchain/modules/$(basename "${m%.zst}")"; \
    done \
    && if [ -n "${BUILD_PROXY}" ]; then export https_proxy="${BUILD_PROXY}" http_proxy="${BUILD_PROXY}"; fi \
    && curl -fsSL -o /opt/raphael/bin/ldid "${LDID_URL}" \
    && echo "${LDID_SHA256}  /opt/raphael/bin/ldid" | sha256sum -c - \
    && chmod 0755 /opt/raphael/bin/ldid \
    && rm -rf /tmp/kernel /var/lib/apt/lists/* /var/cache/apt/* \
        /usr/share/doc/* /usr/share/man/* /usr/share/locale/* /var/log/*

COPY --from=builder /opt/raphael/bin/apfs-fuse /opt/raphael/bin/apfs-fuse
COPY --from=builder /opt/raphael/pylib /opt/raphael/pylib
COPY vm_init.sh /init
RUN chmod 0755 /init

ENV PATH=/opt/raphael/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
ENV PYTHONPATH=/opt/raphael/pylib
ENV LC_ALL=C
ENV TZ=UTC
