# SPDX-License-Identifier: BSD-2-Clause-Patent
"""T-M1-72: host tests for the software crypto_functions_t runtime patch."""

from __future__ import annotations

import hashlib
import hmac
import pathlib
import random
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PATCH_REL = "core/0011-add-software-crypto-functions-runtime-and-registration.patch"
PATCH_DIR = ROOT / "kernel" / "patches" / "xnu-11215.81.4"
PATCH_PATH = PATCH_DIR / PATCH_REL
LICENSE_PATH = PATCH_PATH.with_name(PATCH_PATH.name + ".license")
SERIES_PATH = PATCH_DIR / "series"
RUNTIME_REL = "libkern/crypto/raphael_crypto_runtime.c"
CONF_REL = "libkern/conf/files"
EXPECTED_SERIES = [
    "link/0001-add-external-module-object-link-hook.patch",
    "core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch",
    "core/0002-add-built-in-apple-oss-hfs-filesystem.patch",
    "core/0003-bind-read-only-ufs-root-to-hfs-mount.patch",
    "core/0004-start-usb-glue-before-root-mount.patch",
    "core/0005-enable-read-write-hfs-root-with-flush-durability.patch",
    "core/0006-expose-boot-metadata-from-chosen-for-health-marker.patch",
    "core/0007-add-overnight-arm-init-checkpoint-bars-for-m1-window.patch",
    "core/0008-defer-kprintf.patch",
    "core/0009-gate-pre-oslog-vprintf-on-guard-experiment-branch.patch",
    "core/0010-expand-arm-vm-init-early-l3-window-by-one-twig.patch",
    "core/0011-add-software-crypto-functions-runtime-and-registration.patch",
    "core/0012-make-read-random-and-write-random-safe-before-prng-install.patch",
    "core/0013-builtin-trust-runtime-interfaces.patch",
    "core/0014-add-bsd-init-stage-trace-probes-for-guard.patch",
    "core/0015-builtin-platform-expert-personality.patch",
    "core/0016-add-pe-lockdown-and-expert-start-probes-for-guard.patch",
    "core/0017-route-sm8150-vtimer-ppi19-through-gicv3-group1-irq.patch",
    "core/0018-draw-guard-timer-irq-count-bars-for-exp46.patch",
    "core/0019-register-raphael-boot-cpu-and-set-max-cpus.patch",
    "core/0020-add-exp47-boot-cpu-and-timer-dual-count-guard-probes.patch",
    "core/0021-add-built-in-libpthread-kernel-provider-for-raphael.patch",
]
STRICT_FLAGS = [
    "clang",
    "-std=c11",
    "-O2",
    "-Wall",
    "-Wextra",
    "-Werror",
    "-Wshorten-64-to-32",
    "-Wsign-conversion",
    "-Wimplicit-int-conversion",
    "-Wcast-align",
]
HEADERS = {
    'corecrypto/cc_impl.h': r"""#ifndef RAPHAEL_SHIM_CC_IMPL_H
#define RAPHAEL_SHIM_CC_IMPL_H
typedef enum cc_impl_t {
	CC_IMPL_UNKNOWN = 0,
	CC_IMPL_SHA256_LTC = 1,
	CC_IMPL_AES_ECB_LTC = 11,
	CC_IMPL_SHA1_LTC = 31,
	CC_IMPL_SHA384_LTC = 41,
	CC_IMPL_SHA512_LTC = 51
} cc_impl_t;
#endif
""",
    'corecrypto/ccchacha20poly1305.h': r"""#ifndef RAPHAEL_SHIM_CCCHACHA20POLY1305_H
#define RAPHAEL_SHIM_CCCHACHA20POLY1305_H
#include <stdint.h>
#include <stddef.h>
typedef struct ccchacha20poly1305_ctx {
	uint8_t opaque[64];
} ccchacha20poly1305_ctx;
struct ccchacha20poly1305_info {
	int dummy;
};
#endif
""",
    'corecrypto/ccdigest.h': r"""#ifndef RAPHAEL_SHIM_CCDIGEST_H
#define RAPHAEL_SHIM_CCDIGEST_H
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <corecrypto/cc_impl.h>

#ifndef CC_ALIGNED
#define CC_ALIGNED(x) __attribute__((aligned(x)))
#endif
#define CC_INLINE static inline
#define CC_MAX_ALIGNMENT ((size_t)16)
#define cc_pad_align(_size_) (((_size_) + CC_MAX_ALIGNMENT - 1u) & (~(CC_MAX_ALIGNMENT - 1u)))
#define cc_ctx_n(_type_, _size_) (((_size_) + sizeof(_type_) - 1u) / sizeof(_type_))
#define CC_IGNORE_VLA_WARNINGS \
	_Pragma("GCC diagnostic push") \
	_Pragma("GCC diagnostic ignored \"-Wvla\"")
#define CC_RESTORE_VLA_WARNINGS _Pragma("GCC diagnostic pop")
#define cc_ctx_decl(_type_, _size_, _name_) \
	CC_IGNORE_VLA_WARNINGS \
	_type_ _name_[cc_ctx_n(_type_, (_size_))]; \
	CC_RESTORE_VLA_WARNINGS
#define cc_ctx_decl_vla(_type_, _size_, _name_) \
	CC_IGNORE_VLA_WARNINGS \
	cc_ctx_decl(_type_, _size_, _name_); \
	CC_RESTORE_VLA_WARNINGS

struct ccdigest_ctx {
	uint8_t state[1];
} CC_ALIGNED(8);
typedef struct ccdigest_ctx *ccdigest_ctx_t;

struct ccdigest_state {
	uint8_t state[1];
} CC_ALIGNED(8);
typedef struct ccdigest_state *ccdigest_state_t;

struct ccdigest_info {
	size_t output_size;
	size_t state_size;
	size_t block_size;
	size_t oid_size;
	const unsigned char *oid;
	const void *initial_state;
	void (*compress)(ccdigest_state_t state, size_t nblocks, const void *data);
	void (*final)(const struct ccdigest_info *di, ccdigest_ctx_t ctx,
	    unsigned char *digest);
	cc_impl_t impl;
};

#define ccdigest_ctx_size(_state_size_, _block_size_) \
	((_state_size_) + sizeof(uint64_t) + (_block_size_) + sizeof(unsigned int))
#define ccdigest_di_size(_di_) \
	(ccdigest_ctx_size((_di_)->state_size, (_di_)->block_size))
#define ccdigest_ctx_decl(_state_size_, _block_size_, _name_) \
	cc_ctx_decl(struct ccdigest_ctx, ccdigest_ctx_size(_state_size_, _block_size_), _name_)
#define ccdigest_di_decl(_di_, _name_) \
	cc_ctx_decl_vla(struct ccdigest_ctx, ccdigest_di_size(_di_), _name_)

#define ccdigest_nbits(_di_, _ctx_) \
	(*((uint64_t *)((ccdigest_ctx_t)(_ctx_))->state))
#define ccdigest_state(_di_, _ctx_) \
	((ccdigest_state_t)(((ccdigest_ctx_t)(_ctx_))->state + sizeof(uint64_t)))
#define ccdigest_data(_di_, _ctx_) \
	(((ccdigest_ctx_t)(_ctx_))->state + (_di_)->state_size + sizeof(uint64_t))
#define ccdigest_num(_di_, _ctx_) \
	(*((unsigned int *)(((ccdigest_ctx_t)(_ctx_))->state + (_di_)->state_size + sizeof(uint64_t) + (_di_)->block_size)))

#define ccdigest_u8(_state_) ((uint8_t *)((ccdigest_state_t)(_state_)))
#define ccdigest_u32(_state_) ((uint32_t *)((ccdigest_state_t)(_state_)))
#define ccdigest_u64(_state_) ((uint64_t *)((ccdigest_state_t)(_state_)))

void ccdigest_init(const struct ccdigest_info *di, ccdigest_ctx_t ctx);
void ccdigest_update(const struct ccdigest_info *di, ccdigest_ctx_t ctx,
    size_t len, const void *data);
CC_INLINE void ccdigest_final(const struct ccdigest_info *di,
    ccdigest_ctx_t ctx, unsigned char *digest)
{
	di->final(di, ctx, digest);
}
#endif
""",
    'corecrypto/cchmac.h': r"""#ifndef RAPHAEL_SHIM_CCHMAC_H
#define RAPHAEL_SHIM_CCHMAC_H
#include <corecrypto/ccdigest.h>

struct cchmac_ctx {
	uint8_t b[1];
} CC_ALIGNED(8);
typedef struct cchmac_ctx *cchmac_ctx_t;

#define cchmac_ctx_size(_state_size_, _block_size_) \
	(cc_pad_align(ccdigest_ctx_size(_state_size_, _block_size_)) + (_state_size_))
#define cchmac_di_size(_di_) \
	(cchmac_ctx_size((_di_)->state_size, (_di_)->block_size))
#define cchmac_ctx_decl(_state_size_, _block_size_, _name_) \
	cc_ctx_decl_vla(struct cchmac_ctx, cchmac_ctx_size(_state_size_, _block_size_), _name_)
#define cchmac_di_decl(_di_, _name_) \
	cchmac_ctx_decl((_di_)->state_size, (_di_)->block_size, _name_)

#define cchmac_digest_ctx(_di_, _hc_) ((ccdigest_ctx_t)(_hc_))
#define cchmac_ostate(_di_, _hc_) \
	((ccdigest_state_t)(((cchmac_ctx_t)(_hc_))->b + cc_pad_align(ccdigest_di_size(_di_))))
#define cchmac_ostate32(_di_, _hc_) (ccdigest_u32(cchmac_ostate(_di_, _hc_)))
#define cchmac_istate(_di_, _hc_) \
	(ccdigest_state(_di_, ((ccdigest_ctx_t)(_hc_))))
#define cchmac_istate32(_di_, _hc_) (ccdigest_u32(cchmac_istate(_di_, _hc_)))
#define cchmac_data(_di_, _hc_) (ccdigest_data(_di_, ((ccdigest_ctx_t)(_hc_))))
#define cchmac_num(_di_, _hc_) (ccdigest_num(_di_, ((ccdigest_ctx_t)(_hc_))))
#define cchmac_nbits(_di_, _hc_) (ccdigest_nbits(_di_, ((ccdigest_ctx_t)(_hc_))))

void cchmac_init(const struct ccdigest_info *di, cchmac_ctx_t ctx,
    size_t key_len, const void *key);
void cchmac_update(const struct ccdigest_info *di, cchmac_ctx_t ctx,
    size_t data_len, const void *data);
void cchmac_final(const struct ccdigest_info *di, cchmac_ctx_t ctx,
    unsigned char *mac);
#endif
""",
    'corecrypto/ccmode.h': r"""#ifndef RAPHAEL_SHIM_CCMODE_H
#define RAPHAEL_SHIM_CCMODE_H
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <corecrypto/cc_impl.h>

#define CCMODE_MAX_BLOCK_SIZE 16
#define CCMODE_GCM_DECRYPTOR 78647
#define CCMODE_GCM_ENCRYPTOR 4073947

typedef struct { uint8_t b[16]; } CC_ALIGNED(16) ccecb_ctx;
typedef struct { uint8_t b[16]; } CC_ALIGNED(16) cccbc_ctx;
typedef struct { uint8_t b[16]; } CC_ALIGNED(16) cccbc_iv;
typedef struct { uint8_t b[16]; } CC_ALIGNED(16) ccctr_ctx;
typedef struct { uint8_t b[16]; } CC_ALIGNED(16) ccxts_ctx;
typedef struct { uint8_t b[16]; } CC_ALIGNED(16) ccxts_tweak;
typedef struct { uint8_t b[16]; } CC_ALIGNED(16) ccgcm_ctx;

#define ccecb_ctx_decl(_size_, _name_) cc_ctx_decl_vla(ccecb_ctx, _size_, _name_)
#define cccbc_ctx_decl(_size_, _name_) cc_ctx_decl_vla(cccbc_ctx, _size_, _name_)
#define cccbc_iv_decl(_size_, _name_) cc_ctx_decl_vla(cccbc_iv, _size_, _name_)
#define ccctr_ctx_decl(_size_, _name_) cc_ctx_decl_vla(ccctr_ctx, _size_, _name_)
#define ccxts_ctx_decl(_size_, _name_) cc_ctx_decl_vla(ccxts_ctx, _size_, _name_)
#define ccxts_tweak_decl(_size_, _name_) cc_ctx_decl_vla(ccxts_tweak, _size_, _name_)
#define ccgcm_ctx_decl(_size_, _name_) cc_ctx_decl_vla(ccgcm_ctx, _size_, _name_)

struct ccmode_ecb {
	size_t size;
	size_t block_size;
	int (*init)(const struct ccmode_ecb *ecb, ccecb_ctx *ctx,
	    size_t key_nbytes, const void *key);
	int (*ecb)(const ccecb_ctx *ctx, size_t nblocks, const void *in,
	    void *out);
	void (*roundkey)(const ccecb_ctx *ctx, unsigned int r, void *key);
	cc_impl_t impl;
};

struct ccmode_cbc {
	size_t size;
	size_t block_size;
	int (*init)(const struct ccmode_cbc *cbc, cccbc_ctx *ctx,
	    size_t key_len, const void *key);
	int (*cbc)(const cccbc_ctx *ctx, cccbc_iv *iv, size_t nblocks,
	    const void *in, void *out);
	const void *custom;
};

struct ccmode_ctr {
	size_t size;
	size_t block_size;
	size_t ecb_block_size;
	int (*init)(const struct ccmode_ctr *mode, ccctr_ctx *ctx,
	    size_t key_len, const void *key, const void *iv);
	int (*setctr)(const struct ccmode_ctr *mode, ccctr_ctx *ctx,
	    const void *ctr);
	int (*ctr)(ccctr_ctx *ctx, size_t nbytes, const void *in, void *out);
	const void *custom;
};

struct ccmode_xts {
	size_t size;
	size_t tweak_size;
	size_t block_size;
	int (*init)(const struct ccmode_xts *xts, ccxts_ctx *ctx,
	    size_t key_nbytes, const void *data_key, const void *tweak_key);
	void (*key_sched)(const struct ccmode_xts *xts, ccxts_ctx *ctx,
	    size_t key_nbytes, const void *data_key, const void *tweak_key);
	int (*set_tweak)(const ccxts_ctx *ctx, ccxts_tweak *tweak,
	    const void *iv);
	void *(*xts)(const ccxts_ctx *ctx, ccxts_tweak *tweak,
	    size_t nblocks, const void *in, void *out);
	const void *custom;
	const void *custom1;
	cc_impl_t impl;
};

struct ccmode_gcm {
	size_t size;
	int encdec;
	size_t block_size;
	int (*init)(const struct ccmode_gcm *gcm, ccgcm_ctx *ctx,
	    size_t key_nbytes, const void *key);
	int (*set_iv)(ccgcm_ctx *ctx, size_t iv_nbytes, const void *iv);
	int (*gmac)(ccgcm_ctx *ctx, size_t nbytes, const void *in);
	int (*gcm)(ccgcm_ctx *ctx, size_t nbytes, const void *in, void *out);
	int (*finalize)(ccgcm_ctx *ctx, size_t tag_nbytes, void *tag);
	int (*reset)(ccgcm_ctx *ctx);
	const void *custom;
};
#endif
""",
    'corecrypto/ccrng.h': r"""#ifndef RAPHAEL_SHIM_CCRNG_H
#define RAPHAEL_SHIM_CCRNG_H
#include <stddef.h>
struct ccrng_state {
	int (*generate)(struct ccrng_state *rng, size_t outlen, void *out);
};
struct ccrng_state *ccrng(int *error);
#endif
""",
    'corecrypto/ccrsa.h': r"""#ifndef RAPHAEL_SHIM_CCRSA_H
#define RAPHAEL_SHIM_CCRSA_H
#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>
struct ccrsa_pub_ctx;
typedef struct ccrsa_pub_ctx *ccrsa_pub_ctx_t;
#endif
""",
    'kern/startup.h': r"""#ifndef RAPHAEL_SHIM_KERN_STARTUP_H
#define RAPHAEL_SHIM_KERN_STARTUP_H
#define STARTUP(subsystem, rank, func) \
	static void (*const __attribute__((unused)) raphael_startup_ref_##func)(void) = (func)
#endif
""",
    'libkern/crypto/aes.h': r"""#ifndef RAPHAEL_SHIM_AES_H
#define RAPHAEL_SHIM_AES_H
#include <corecrypto/ccmode.h>
#define AES_BLOCK_SIZE 16
#define AES_CBC_CTX_MAX_SIZE 280
typedef struct {
	cccbc_ctx_decl(AES_CBC_CTX_MAX_SIZE, ctx);
} aes_decrypt_ctx;
typedef struct {
	cccbc_ctx_decl(AES_CBC_CTX_MAX_SIZE, ctx);
} aes_encrypt_ctx;
typedef int aes_rval;
#define aes_good 0
#define aes_error -1
aes_rval aes_encrypt_key(const unsigned char *key, int key_len,
    aes_encrypt_ctx cx[1]);
aes_rval aes_encrypt_key128(const unsigned char *key, aes_encrypt_ctx cx[1]);
aes_rval aes_encrypt_key256(const unsigned char *key, aes_encrypt_ctx cx[1]);
aes_rval aes_encrypt(const unsigned char *in, unsigned char *out,
    aes_encrypt_ctx cx[1]);
aes_rval aes_encrypt_cbc(const unsigned char *in_blk,
    const unsigned char *in_iv, unsigned int num_blk,
    unsigned char *out_blk, aes_encrypt_ctx cx[1]);
aes_rval aes_decrypt_key(const unsigned char *key, int key_len,
    aes_decrypt_ctx cx[1]);
aes_rval aes_decrypt_key128(const unsigned char *key, aes_decrypt_ctx cx[1]);
aes_rval aes_decrypt_key256(const unsigned char *key, aes_decrypt_ctx cx[1]);
aes_rval aes_decrypt(const unsigned char *in, unsigned char *out,
    aes_decrypt_ctx cx[1]);
aes_rval aes_decrypt_cbc(const unsigned char *in_blk,
    const unsigned char *in_iv, unsigned int num_blk,
    unsigned char *out_blk, aes_decrypt_ctx cx[1]);
#endif
""",
    'libkern/crypto/crypto.h': r"""#ifndef RAPHAEL_SHIM_CRYPTO_CRYPTO_H
#define RAPHAEL_SHIM_CRYPTO_CRYPTO_H
#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>
#include <sys/cdefs.h>
#endif
""",
    'libkern/crypto/crypto_internal.h': r"""#ifndef RAPHAEL_SHIM_CRYPTO_INTERNAL_H
#define RAPHAEL_SHIM_CRYPTO_INTERNAL_H
#include <libkern/crypto/crypto.h>
#include <libkern/crypto/register_crypto.h>
extern crypto_functions_t g_crypto_funcs;
#endif
""",
    'libkern/crypto/rand.h': r"""#ifndef RAPHAEL_SHIM_RAND_H
#define RAPHAEL_SHIM_RAND_H
#include <libkern/crypto/crypto.h>
typedef void *crypto_random_ctx_t;
#define CRYPTO_RANDOM_MAX_CTX_SIZE ((size_t)256)
typedef void (*crypto_random_generate_fn_t)(crypto_random_ctx_t ctx,
    void *random, size_t random_size);
typedef void (*crypto_random_uniform_fn_t)(crypto_random_ctx_t ctx,
    uint64_t bound, uint64_t *random);
typedef size_t (*crypto_random_kmem_ctx_size_fn_t)(void);
typedef void (*crypto_random_kmem_init_fn_t)(crypto_random_ctx_t ctx);
#endif
""",
    'libkern/crypto/register_crypto.h': r"""#ifndef RAPHAEL_SHIM_REGISTER_CRYPTO_H
#define RAPHAEL_SHIM_REGISTER_CRYPTO_H
#include <libkern/crypto/crypto.h>
#include <libkern/crypto/rand.h>
#include <corecrypto/ccdigest.h>
#include <corecrypto/cchmac.h>
#include <corecrypto/ccmode.h>
#include <corecrypto/ccrng.h>
#include <corecrypto/ccrsa.h>
#include <corecrypto/ccchacha20poly1305.h>

typedef void (*ccdigest_init_fn_t)(const struct ccdigest_info *di,
    ccdigest_ctx_t ctx);
typedef void (*ccdigest_update_fn_t)(const struct ccdigest_info *di,
    ccdigest_ctx_t ctx, unsigned long len, const void *data);
typedef void (*ccdigest_final_fn_t)(const struct ccdigest_info *di,
    ccdigest_ctx_t ctx, void *digest);
typedef void (*ccdigest_fn_t)(const struct ccdigest_info *di,
    unsigned long len, const void *data, void *digest);

typedef void (*cchmac_init_fn_t)(const struct ccdigest_info *di,
    cchmac_ctx_t ctx, unsigned long key_len, const void *key);
typedef void (*cchmac_update_fn_t)(const struct ccdigest_info *di,
    cchmac_ctx_t ctx, unsigned long data_len, const void *data);
typedef void (*cchmac_final_fn_t)(const struct ccdigest_info *di,
    cchmac_ctx_t ctx, unsigned char *mac);
typedef void (*cchmac_fn_t)(const struct ccdigest_info *di,
    unsigned long key_len, const void *key, unsigned long data_len,
    const void *data, unsigned char *mac);

typedef int (*ccgcm_init_with_iv_fn_t)(const struct ccmode_gcm *mode,
    ccgcm_ctx *ctx, size_t key_nbytes, const void *key, const void *iv);
typedef int (*ccgcm_inc_iv_fn_t)(const struct ccmode_gcm *mode,
    ccgcm_ctx *ctx, void *iv);

typedef const struct ccchacha20poly1305_fns {
	const struct ccchacha20poly1305_info *(*info)(void);
	int (*init)(const struct ccchacha20poly1305_info *info,
	    ccchacha20poly1305_ctx *ctx, const uint8_t *key);
	int (*reset)(const struct ccchacha20poly1305_info *info,
	    ccchacha20poly1305_ctx *ctx);
	int (*setnonce)(const struct ccchacha20poly1305_info *info,
	    ccchacha20poly1305_ctx *ctx, const uint8_t *nonce);
	int (*incnonce)(const struct ccchacha20poly1305_info *info,
	    ccchacha20poly1305_ctx *ctx, uint8_t *nonce);
	int (*aad)(const struct ccchacha20poly1305_info *info,
	    ccchacha20poly1305_ctx *ctx, size_t nbytes, const void *aad);
	int (*encrypt)(const struct ccchacha20poly1305_info *info,
	    ccchacha20poly1305_ctx *ctx, size_t nbytes, const void *ptext,
	    void *ctext);
	int (*finalize)(const struct ccchacha20poly1305_info *info,
	    ccchacha20poly1305_ctx *ctx, uint8_t *tag);
	int (*decrypt)(const struct ccchacha20poly1305_info *info,
	    ccchacha20poly1305_ctx *ctx, size_t nbytes, const void *ctext,
	    void *ptext);
	int (*verify)(const struct ccchacha20poly1305_info *info,
	    ccchacha20poly1305_ctx *ctx, const uint8_t *tag);
} *ccchacha20poly1305_fns_t;

typedef int (*ccdes_key_is_weak_fn_t)(void *key, unsigned long length);
typedef void (*ccdes_key_set_odd_parity_fn_t)(void *key,
    unsigned long length);

typedef size_t (*ccpad_cts3_crypt_fn_t)(const struct ccmode_cbc *cbc,
    cccbc_ctx *cbc_key, cccbc_iv *iv, size_t nbytes, const void *in,
    void *out);

typedef struct ccrng_state *(*ccrng_fn_t)(int *error);

typedef int (*ccrsa_make_pub_fn_t)(ccrsa_pub_ctx_t pubk,
    size_t exp_nbytes, const uint8_t *exp,
    size_t mod_nbytes, const uint8_t *mod);
typedef int (*ccrsa_verify_pkcs1v15_fn_t)(ccrsa_pub_ctx_t key,
    const uint8_t *oid, size_t digest_len, const uint8_t *digest,
    size_t sig_len, const uint8_t *sig, bool *valid);

typedef enum crypto_digest_alg_t {
	CRYPTO_DIGEST_ALG_NONE,
	CRYPTO_DIGEST_ALG_MD5,
	CRYPTO_DIGEST_ALG_SHA1,
	CRYPTO_DIGEST_ALG_SHA256,
	CRYPTO_DIGEST_ALG_SHA384,
	CRYPTO_DIGEST_ALG_SHA512
} crypto_digest_alg_t;

typedef size_t (*crypto_digest_ctx_size_fn_t)(crypto_digest_alg_t alg);
typedef void (*crypto_digest_init_fn_t)(crypto_digest_alg_t alg,
    void *ctx, size_t ctx_size);
typedef void (*crypto_digest_update_fn_t)(crypto_digest_alg_t alg,
    void *ctx, size_t ctx_size, const void *data, size_t data_size);
typedef void (*crypto_digest_final_fn_t)(crypto_digest_alg_t alg,
    void *ctx, size_t ctx_size, void *digest, size_t digest_size);
typedef void (*crypto_digest_fn_t)(crypto_digest_alg_t alg,
    const void *data, size_t data_size, void *digest, size_t digest_size);

typedef size_t (*crypto_hmac_ctx_size_fn_t)(crypto_digest_alg_t alg);
typedef void (*crypto_hmac_init_fn_t)(crypto_digest_alg_t alg, void *ctx,
    size_t ctx_size, const void *key, size_t key_size);
typedef void (*crypto_hmac_update_fn_t)(crypto_digest_alg_t alg,
    void *ctx, size_t ctx_size, const void *data, size_t data_size);
typedef void (*crypto_hmac_final_generate_fn_t)(crypto_digest_alg_t alg,
    void *ctx, size_t ctx_size, void *tag, size_t tag_size);
typedef bool (*crypto_hmac_final_verify_fn_t)(crypto_digest_alg_t alg,
    void *ctx, size_t ctx_size, const void *tag, size_t tag_size);
typedef void (*crypto_hmac_generate_fn_t)(crypto_digest_alg_t alg,
    const void *key, size_t key_size, const void *data, size_t data_size,
    void *tag, size_t tag_size);
typedef bool (*crypto_hmac_verify_fn_t)(crypto_digest_alg_t alg,
    const void *key, size_t key_size, const void *data, size_t data_size,
    const void *tag, size_t tag_size);

typedef struct crypto_functions {
	ccdigest_init_fn_t ccdigest_init_fn;
	ccdigest_update_fn_t ccdigest_update_fn;
	ccdigest_final_fn_t ccdigest_final_fn;
	ccdigest_fn_t ccdigest_fn;
	const struct ccdigest_info *ccmd5_di;
	const struct ccdigest_info *ccsha1_di;
	const struct ccdigest_info *ccsha256_di;
	const struct ccdigest_info *ccsha384_di;
	const struct ccdigest_info *ccsha512_di;

	cchmac_init_fn_t cchmac_init_fn;
	cchmac_update_fn_t cchmac_update_fn;
	cchmac_final_fn_t cchmac_final_fn;
	cchmac_fn_t cchmac_fn;

	const struct ccmode_ecb *ccaes_ecb_encrypt;
	const struct ccmode_ecb *ccaes_ecb_decrypt;
	const struct ccmode_cbc *ccaes_cbc_encrypt;
	const struct ccmode_cbc *ccaes_cbc_decrypt;
	const struct ccmode_ctr *ccaes_ctr_crypt;
	const struct ccmode_xts *ccaes_xts_encrypt;
	const struct ccmode_xts *ccaes_xts_decrypt;
	const struct ccmode_gcm *ccaes_gcm_encrypt;
	const struct ccmode_gcm *ccaes_gcm_decrypt;

	ccgcm_init_with_iv_fn_t ccgcm_init_with_iv_fn;
	ccgcm_inc_iv_fn_t ccgcm_inc_iv_fn;
	ccchacha20poly1305_fns_t ccchacha20poly1305_fns;

	const struct ccmode_ecb *ccdes_ecb_encrypt;
	const struct ccmode_ecb *ccdes_ecb_decrypt;
	const struct ccmode_cbc *ccdes_cbc_encrypt;
	const struct ccmode_cbc *ccdes_cbc_decrypt;
	const struct ccmode_ecb *cctdes_ecb_encrypt;
	const struct ccmode_ecb *cctdes_ecb_decrypt;
	const struct ccmode_cbc *cctdes_cbc_encrypt;
	const struct ccmode_cbc *cctdes_cbc_decrypt;
	ccdes_key_is_weak_fn_t ccdes_key_is_weak_fn;
	ccdes_key_set_odd_parity_fn_t ccdes_key_set_odd_parity_fn;
	ccpad_cts3_crypt_fn_t ccpad_cts3_encrypt_fn;
	ccpad_cts3_crypt_fn_t ccpad_cts3_decrypt_fn;

	ccrng_fn_t ccrng_fn;

	ccrsa_make_pub_fn_t ccrsa_make_pub_fn;
	ccrsa_verify_pkcs1v15_fn_t ccrsa_verify_pkcs1v15_fn;

	crypto_random_generate_fn_t random_generate_fn;
	crypto_random_uniform_fn_t random_uniform_fn;
	crypto_random_kmem_ctx_size_fn_t random_kmem_ctx_size_fn;
	crypto_random_kmem_init_fn_t random_kmem_init_fn;

	crypto_digest_ctx_size_fn_t digest_ctx_size_fn;
	crypto_digest_init_fn_t digest_init_fn;
	crypto_digest_update_fn_t digest_update_fn;
	crypto_digest_final_fn_t digest_final_fn;
	crypto_digest_fn_t digest_fn;

	crypto_hmac_ctx_size_fn_t hmac_ctx_size_fn;
	crypto_hmac_init_fn_t hmac_init_fn;
	crypto_hmac_update_fn_t hmac_update_fn;
	crypto_hmac_final_generate_fn_t hmac_final_generate_fn;
	crypto_hmac_final_verify_fn_t hmac_final_verify_fn;
	crypto_hmac_generate_fn_t hmac_generate_fn;
	crypto_hmac_verify_fn_t hmac_verify_fn;
} *crypto_functions_t;

int register_crypto_functions(const crypto_functions_t funcs);
#endif
""",
    'sys/cdefs.h': r"""#ifndef RAPHAEL_SHIM_SYS_CDEFS_H
#define RAPHAEL_SHIM_SYS_CDEFS_H
#include_next <sys/cdefs.h>
#ifndef __BEGIN_DECLS
#define __BEGIN_DECLS
#define __END_DECLS
#endif
#ifndef __unused
#define __unused __attribute__((unused))
#endif
#endif
""",
    'sys/random.h': r"""#ifndef RAPHAEL_SHIM_SYS_RANDOM_H
#define RAPHAEL_SHIM_SYS_RANDOM_H
#include <sys/types.h>
void read_frandom(void *buffer, u_int numBytes);
#endif
""",
    'sys/types.h': r"""#ifndef RAPHAEL_SHIM_SYS_TYPES_H
#define RAPHAEL_SHIM_SYS_TYPES_H
#include_next <sys/types.h>
#include <stddef.h>
#include <stdint.h>
typedef unsigned int u_int;
#endif
""",
}

HARNESS_C = r"""#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdarg.h>
#include <sys/types.h>
#include <sys/cdefs.h>
#include <libkern/crypto/crypto.h>
#include <libkern/crypto/register_crypto.h>
#include <libkern/crypto/crypto_internal.h>
#include <libkern/crypto/rand.h>
#include <libkern/crypto/aes.h>
#include <corecrypto/ccdigest.h>
#include <corecrypto/cchmac.h>
#include <corecrypto/ccmode.h>

#include "raphael_crypto_runtime.c"

crypto_functions_t g_crypto_funcs = NULL;
static int h_register_calls = 0;

int
register_crypto_functions(const crypto_functions_t funcs)
{
	h_register_calls++;
	if (g_crypto_funcs != NULL) {
		return -1;
	}
	g_crypto_funcs = funcs;
	return 0;
}

static uint64_t h_random_state = 0x9e3779b97f4a7c15ULL;
static size_t h_read_frandom_calls = 0;
static size_t h_read_frandom_bytes = 0;

void
read_frandom(void *buffer, u_int numBytes)
{
	unsigned char *out = (unsigned char *)buffer;
	h_read_frandom_calls++;
	h_read_frandom_bytes += (size_t)numBytes;
	for (u_int i = 0; i < numBytes; i++) {
		h_random_state = h_random_state * 6364136223846793005ULL +
		    1442695040888963407ULL;
		out[i] = (unsigned char)(h_random_state >> 33);
	}
}

static void
panic(const char *fmt, ...) __attribute__((noreturn, format(printf, 1, 2)));

static void
panic(const char *fmt, ...)
{
	va_list ap;
	fputs("PANIC: ", stderr);
	va_start(ap, fmt);
	vfprintf(stderr, fmt, ap);
	va_end(ap);
	fputc('\n', stderr);
	abort();
}

static void
h_fail(const char *name)
{
	printf("FAIL: %s\n", name);
	fflush(stdout);
	exit(1);
}

static uint8_t *
h_ctx_state_bytes(ccdigest_ctx_t ctx)
{
	return ctx->state + sizeof(uint64_t);
}

static ccdigest_state_t
h_ctx_state(ccdigest_ctx_t ctx)
{
	return (ccdigest_state_t)(uintptr_t)h_ctx_state_bytes(ctx);
}

static uint8_t *
h_ctx_data_bytes(const struct ccdigest_info *di, ccdigest_ctx_t ctx)
{
	return ctx->state + di->state_size + sizeof(uint64_t);
}

static uint64_t
h_ctx_get_nbits(ccdigest_ctx_t ctx)
{
	uint64_t value = 0u;
	memcpy(&value, ctx->state, sizeof(value));
	return value;
}

static void
h_ctx_set_nbits(ccdigest_ctx_t ctx, uint64_t value)
{
	memcpy(ctx->state, &value, sizeof(value));
}

static unsigned int
h_ctx_get_num(const struct ccdigest_info *di, ccdigest_ctx_t ctx)
{
	unsigned int value = 0u;
	memcpy(&value, h_ctx_data_bytes(di, ctx) + di->block_size,
	    sizeof(value));
	return value;
}

static void
h_ctx_set_num(const struct ccdigest_info *di, ccdigest_ctx_t ctx,
    unsigned int value)
{
	memcpy(h_ctx_data_bytes(di, ctx) + di->block_size, &value,
	    sizeof(value));
}

void
ccdigest_init(const struct ccdigest_info *di, ccdigest_ctx_t ctx)
{
	memcpy(h_ctx_state_bytes(ctx), di->initial_state, di->state_size);
	h_ctx_set_nbits(ctx, 0u);
	h_ctx_set_num(di, ctx, 0u);
}

void
ccdigest_update(const struct ccdigest_info *di, ccdigest_ctx_t ctx,
    size_t len, const void *data)
{
	const uint8_t *data_ptr = (const uint8_t *)data;

	if (h_ctx_get_num(di, ctx) >= di->block_size) {
		h_ctx_set_num(di, ctx, 0u);
	}
	while (len > 0u) {
		if (h_ctx_get_num(di, ctx) == 0u && len > di->block_size) {
			size_t nblocks = len / di->block_size;
			size_t nbytes = nblocks * di->block_size;
			di->compress(h_ctx_state(ctx), nblocks, data_ptr);
			len -= nbytes;
			data_ptr += nbytes;
			h_ctx_set_nbits(ctx, h_ctx_get_nbits(ctx) +
			    (uint64_t)nbytes * 8u);
		} else {
			size_t n = di->block_size -
			    (size_t)h_ctx_get_num(di, ctx);
			if (n > len) {
				n = len;
			}
			unsigned int num = h_ctx_get_num(di, ctx);
			memcpy(h_ctx_data_bytes(di, ctx) + num, data_ptr, n);
			h_ctx_set_num(di, ctx, num + (unsigned int)n);
			len -= n;
			data_ptr += n;
			if (h_ctx_get_num(di, ctx) == di->block_size) {
				di->compress(h_ctx_state(ctx), 1u,
				    h_ctx_data_bytes(di, ctx));
				h_ctx_set_nbits(ctx, h_ctx_get_nbits(ctx) +
				    (uint64_t)h_ctx_get_num(di, ctx) * 8u);
				h_ctx_set_num(di, ctx, 0u);
			}
		}
	}
}

void
cchmac_init(const struct ccdigest_info *di, cchmac_ctx_t hc,
    size_t key_len, const void *key_data)
{
	const unsigned char *key = (const unsigned char *)key_data;
	ccdigest_ctx_t dctx = (ccdigest_ctx_t)(uintptr_t)hc;
	uint8_t *data = h_ctx_data_bytes(di, dctx);
	unsigned char *base = (unsigned char *)(void *)hc;
	uint8_t *ostate = base + cc_pad_align(ccdigest_di_size(di));
	size_t byte = 0u;

	if (key_len <= di->block_size) {
		for (; byte < key_len; byte++) {
			data[byte] = (unsigned char)(key[byte] ^ 0x5cu);
		}
	} else {
		ccdigest_init(di, dctx);
		ccdigest_update(di, dctx, key_len, key);
		ccdigest_final(di, dctx, data);
		key_len = di->output_size;
		for (; byte < key_len; byte++) {
			data[byte] ^= 0x5cu;
		}
	}
	if (key_len < di->block_size) {
		memset(data + key_len, 0x5c, di->block_size - key_len);
	}
	memcpy(ostate, di->initial_state, di->state_size);
	di->compress((ccdigest_state_t)(uintptr_t)ostate, 1u, data);
	for (byte = 0u; byte < di->block_size; byte++) {
		data[byte] ^= (unsigned char)(0x5cu ^ 0x36u);
	}
	uint8_t *istate = h_ctx_state_bytes(dctx);
	memcpy(istate, di->initial_state, di->state_size);
	di->compress((ccdigest_state_t)(uintptr_t)istate, 1u, data);
	h_ctx_set_num(di, dctx, 0u);
	h_ctx_set_nbits(dctx, (uint64_t)di->block_size * 8u);
}

void
cchmac_update(const struct ccdigest_info *di, cchmac_ctx_t hc,
    size_t data_len, const void *data)
{
	ccdigest_update(di, (ccdigest_ctx_t)(uintptr_t)hc, data_len, data);
}

void
cchmac_final(const struct ccdigest_info *di, cchmac_ctx_t hc,
    unsigned char *mac)
{
	ccdigest_ctx_t dctx = (ccdigest_ctx_t)(uintptr_t)hc;
	uint8_t *data = h_ctx_data_bytes(di, dctx);
	unsigned char *base = (unsigned char *)(void *)hc;
	uint8_t *ostate = base + cc_pad_align(ccdigest_di_size(di));

	ccdigest_final(di, dctx, data);
	h_ctx_set_num(di, dctx, (unsigned int)di->output_size);
	h_ctx_set_nbits(dctx, (uint64_t)di->block_size * 8u);
	memcpy(h_ctx_state_bytes(dctx), ostate, di->state_size);
	ccdigest_final(di, dctx, mac);
}

typedef struct sha1_ctxt {
	union {
		uint8_t b8[20];
		uint32_t b32[5];
	} h;
	union {
		uint8_t b8[8];
		uint32_t b32[2];
		uint64_t b64[1];
	} c;
	union {
		uint8_t b8[64];
		uint32_t b32[16];
	} m;
	uint8_t count;
} SHA1_CTX;

#define MD5_DIGEST_LENGTH 16
typedef struct {
	uint32_t state[4];
	uint32_t count[2];
	unsigned char buffer[64];
} MD5_CTX;

typedef struct {
	ccdigest_ctx_decl(32u, 64u, ctx);
} SHA256_CTX;

typedef struct {
	ccdigest_ctx_decl(64u, 128u, ctx);
} SHA512_CTX;
typedef SHA512_CTX SHA384_CTX;

_Static_assert(sizeof(struct crypto_functions) == 448u,
    "crypto_functions_t size");
_Static_assert(offsetof(struct crypto_functions, ccsha1_di) == 0x28u,
    "ccsha1_di offset");
_Static_assert(sizeof(SHA1_CTX) == 104u, "SHA1_CTX size");
_Static_assert(sizeof(MD5_CTX) == 88u, "MD5_CTX size");
_Static_assert(sizeof(SHA256_CTX) == 112u, "SHA256_CTX size");
_Static_assert(sizeof(SHA512_CTX) == 208u, "SHA512_CTX size");
_Static_assert(sizeof(aes_encrypt_ctx) == 288u, "aes_encrypt_ctx size");
_Static_assert(sizeof(aes_decrypt_ctx) == 288u, "aes_decrypt_ctx size");

static void
h_di_to_sha1(const struct ccdigest_info *di, ccdigest_ctx_t di_ctx,
    SHA1_CTX *ctx)
{
	ctx->c.b64[0] = h_ctx_get_nbits(di_ctx) / 8u +
	    (uint64_t)h_ctx_get_num(di, di_ctx);
	memcpy(ctx->m.b8, h_ctx_data_bytes(di, di_ctx), di->block_size);
	memcpy(ctx->h.b8, h_ctx_state_bytes(di_ctx), di->state_size);
}

static void
h_sha1_to_di(const struct ccdigest_info *di, SHA1_CTX *ctx,
    ccdigest_ctx_t di_ctx)
{
	uint64_t count = ctx->c.b64[0];
	unsigned int num = (unsigned int)(count % (uint64_t)di->block_size);
	h_ctx_set_num(di, di_ctx, num);
	h_ctx_set_nbits(di_ctx, (count - (uint64_t)num) * 8u);
	memcpy(h_ctx_data_bytes(di, di_ctx), ctx->m.b8, di->block_size);
	memcpy(h_ctx_state_bytes(di_ctx), ctx->h.b8, di->state_size);
}

void
SHA1Init(SHA1_CTX *ctx)
{
	const struct ccdigest_info *di = g_crypto_funcs->ccsha1_di;
	ccdigest_di_decl(di, di_ctx);
	g_crypto_funcs->ccdigest_init_fn(di, di_ctx);
	h_di_to_sha1(di, di_ctx, ctx);
}

void
SHA1Update(SHA1_CTX *ctx, const void *data, size_t len)
{
	const struct ccdigest_info *di = g_crypto_funcs->ccsha1_di;
	ccdigest_di_decl(di, di_ctx);
	h_sha1_to_di(di, ctx, di_ctx);
	g_crypto_funcs->ccdigest_update_fn(di, di_ctx, (unsigned long)len,
	    data);
	h_di_to_sha1(di, di_ctx, ctx);
}

void
SHA1Final(void *digest, SHA1_CTX *ctx)
{
	const struct ccdigest_info *di = g_crypto_funcs->ccsha1_di;
	ccdigest_di_decl(di, di_ctx);
	h_sha1_to_di(di, ctx, di_ctx);
	ccdigest_final(di, di_ctx, (unsigned char *)digest);
}

static uint64_t
h_md5_get_count(const MD5_CTX *ctx)
{
	return (((uint64_t)ctx->count[0]) << 32) | (uint64_t)ctx->count[1];
}

static void
h_md5_set_count(MD5_CTX *ctx, uint64_t count)
{
	ctx->count[0] = (uint32_t)(count >> 32);
	ctx->count[1] = (uint32_t)count;
}

static void
h_di_to_md5(const struct ccdigest_info *di, ccdigest_ctx_t di_ctx,
    MD5_CTX *ctx)
{
	h_md5_set_count(ctx, h_ctx_get_nbits(di_ctx) / 8u +
	    (uint64_t)h_ctx_get_num(di, di_ctx));
	memcpy(ctx->buffer, h_ctx_data_bytes(di, di_ctx), di->block_size);
	memcpy(ctx->state, h_ctx_state_bytes(di_ctx), di->state_size);
}

static void
h_md5_to_di(const struct ccdigest_info *di, MD5_CTX *ctx,
    ccdigest_ctx_t di_ctx)
{
	uint64_t count = h_md5_get_count(ctx);
	unsigned int num = (unsigned int)(count % (uint64_t)di->block_size);
	h_ctx_set_num(di, di_ctx, num);
	h_ctx_set_nbits(di_ctx, (count - (uint64_t)num) * 8u);
	memcpy(h_ctx_data_bytes(di, di_ctx), ctx->buffer, di->block_size);
	memcpy(h_ctx_state_bytes(di_ctx), ctx->state, di->state_size);
}

void
MD5Init(MD5_CTX *ctx)
{
	const struct ccdigest_info *di = g_crypto_funcs->ccmd5_di;
	ccdigest_di_decl(di, di_ctx);
	g_crypto_funcs->ccdigest_init_fn(di, di_ctx);
	h_di_to_md5(di, di_ctx, ctx);
}

void
MD5Update(MD5_CTX *ctx, const void *data, unsigned int len)
{
	const struct ccdigest_info *di = g_crypto_funcs->ccmd5_di;
	ccdigest_di_decl(di, di_ctx);
	h_md5_to_di(di, ctx, di_ctx);
	g_crypto_funcs->ccdigest_update_fn(di, di_ctx, (unsigned long)len,
	    data);
	h_di_to_md5(di, di_ctx, ctx);
}

void
MD5Final(unsigned char digest[MD5_DIGEST_LENGTH], MD5_CTX *ctx)
{
	const struct ccdigest_info *di = g_crypto_funcs->ccmd5_di;
	ccdigest_di_decl(di, di_ctx);
	h_md5_to_di(di, ctx, di_ctx);
	ccdigest_final(di, di_ctx, digest);
}

void
SHA256_Init(SHA256_CTX *ctx)
{
	const struct ccdigest_info *di = g_crypto_funcs->ccsha256_di;
	if (ccdigest_di_size(di) > sizeof(SHA256_CTX)) {
		panic("%s: inconsistent size for SHA256 context", __FUNCTION__);
	}
	g_crypto_funcs->ccdigest_init_fn(di, ctx->ctx);
}

void
SHA256_Update(SHA256_CTX *ctx, const void *data, size_t len)
{
	const struct ccdigest_info *di = g_crypto_funcs->ccsha256_di;
	g_crypto_funcs->ccdigest_update_fn(di, ctx->ctx,
	    (unsigned long)len, data);
}

void
SHA256_Final(void *digest, SHA256_CTX *ctx)
{
	const struct ccdigest_info *di = g_crypto_funcs->ccsha256_di;
	ccdigest_final(di, ctx->ctx, (unsigned char *)digest);
}

void
SHA384_Init(SHA384_CTX *ctx)
{
	const struct ccdigest_info *di = g_crypto_funcs->ccsha384_di;
	if (ccdigest_di_size(di) > sizeof(SHA384_CTX)) {
		panic("%s: inconsistent size for SHA384 context", __FUNCTION__);
	}
	g_crypto_funcs->ccdigest_init_fn(di, ctx->ctx);
}

void
SHA384_Update(SHA384_CTX *ctx, const void *data, size_t len)
{
	const struct ccdigest_info *di = g_crypto_funcs->ccsha384_di;
	g_crypto_funcs->ccdigest_update_fn(di, ctx->ctx,
	    (unsigned long)len, data);
}

void
SHA384_Final(void *digest, SHA384_CTX *ctx)
{
	const struct ccdigest_info *di = g_crypto_funcs->ccsha384_di;
	ccdigest_final(di, ctx->ctx, (unsigned char *)digest);
}

void
SHA512_Init(SHA512_CTX *ctx)
{
	const struct ccdigest_info *di = g_crypto_funcs->ccsha512_di;
	if (ccdigest_di_size(di) > sizeof(SHA512_CTX)) {
		panic("%s: inconsistent size for SHA512 context", __FUNCTION__);
	}
	g_crypto_funcs->ccdigest_init_fn(di, ctx->ctx);
}

void
SHA512_Update(SHA512_CTX *ctx, const void *data, size_t len)
{
	const struct ccdigest_info *di = g_crypto_funcs->ccsha512_di;
	g_crypto_funcs->ccdigest_update_fn(di, ctx->ctx,
	    (unsigned long)len, data);
}

void
SHA512_Final(void *digest, SHA512_CTX *ctx)
{
	const struct ccdigest_info *di = g_crypto_funcs->ccsha512_di;
	ccdigest_final(di, ctx->ctx, (unsigned char *)digest);
}

static int
h_cccbc_init(const struct ccmode_cbc *mode, cccbc_ctx *ctx,
    size_t key_len, const void *key)
{
	return mode->init(mode, ctx, key_len, key);
}

static int
h_cccbc_set_iv(const struct ccmode_cbc *mode, cccbc_iv *iv_ctx,
    const void *iv)
{
	if (iv != NULL) {
		memcpy(iv_ctx, iv, mode->block_size);
	} else {
		memset(iv_ctx, 0, mode->block_size);
	}
	return 0;
}

static int
h_cccbc_update(const struct ccmode_cbc *mode, const cccbc_ctx *ctx,
    cccbc_iv *iv, size_t nblocks, const void *in, void *out)
{
	return mode->cbc(ctx, iv, nblocks, in, out);
}

aes_rval
aes_encrypt_key(const unsigned char *key, int key_len,
    aes_encrypt_ctx cx[1])
{
	const struct ccmode_cbc *cbc = g_crypto_funcs->ccaes_cbc_encrypt;
	if (cbc->size > sizeof(aes_encrypt_ctx)) {
		panic("%s: inconsistent size for AES encrypt context",
		    __FUNCTION__);
	}
	return h_cccbc_init(cbc, cx[0].ctx, (size_t)key_len, key);
}

aes_rval
aes_encrypt_cbc(const unsigned char *in_blk,
    const unsigned char *in_iv, unsigned int num_blk,
    unsigned char *out_blk, aes_encrypt_ctx cx[1])
{
	const struct ccmode_cbc *cbc = g_crypto_funcs->ccaes_cbc_encrypt;
	cccbc_iv_decl(cbc->block_size, ctx_iv);
	int rc = h_cccbc_set_iv(cbc, ctx_iv, in_iv);
	if (rc != 0) {
		return rc;
	}
	return h_cccbc_update(cbc, cx[0].ctx, ctx_iv,
	    (size_t)num_blk, in_blk, out_blk);
}

aes_rval
aes_encrypt(const unsigned char *in_blk, unsigned char *out_blk,
    aes_encrypt_ctx cx[1])
{
	return aes_encrypt_cbc(in_blk, NULL, 1u, out_blk, cx);
}

aes_rval
aes_decrypt_key(const unsigned char *key, int key_len,
    aes_decrypt_ctx cx[1])
{
	const struct ccmode_cbc *cbc = g_crypto_funcs->ccaes_cbc_decrypt;
	if (cbc->size > sizeof(aes_decrypt_ctx)) {
		panic("%s: inconsistent size for AES decrypt context",
		    __FUNCTION__);
	}
	return h_cccbc_init(cbc, cx[0].ctx, (size_t)key_len, key);
}

aes_rval
aes_decrypt_cbc(const unsigned char *in_blk,
    const unsigned char *in_iv, unsigned int num_blk,
    unsigned char *out_blk, aes_decrypt_ctx cx[1])
{
	const struct ccmode_cbc *cbc = g_crypto_funcs->ccaes_cbc_decrypt;
	cccbc_iv_decl(cbc->block_size, ctx_iv);
	int rc = h_cccbc_set_iv(cbc, ctx_iv, in_iv);
	if (rc != 0) {
		return rc;
	}
	return h_cccbc_update(cbc, cx[0].ctx, ctx_iv,
	    (size_t)num_blk, in_blk, out_blk);
}

aes_rval
aes_decrypt(const unsigned char *in_blk, unsigned char *out_blk,
    aes_decrypt_ctx cx[1])
{
	return aes_decrypt_cbc(in_blk, NULL, 1u, out_blk, cx);
}

aes_rval
aes_encrypt_key128(const unsigned char *key, aes_encrypt_ctx cx[1])
{
	return aes_encrypt_key(key, 16, cx);
}

aes_rval
aes_decrypt_key128(const unsigned char *key, aes_decrypt_ctx cx[1])
{
	return aes_decrypt_key(key, 16, cx);
}

aes_rval
aes_encrypt_key256(const unsigned char *key, aes_encrypt_ctx cx[1])
{
	return aes_encrypt_key(key, 32, cx);
}

aes_rval
aes_decrypt_key256(const unsigned char *key, aes_decrypt_ctx cx[1])
{
	return aes_decrypt_key(key, 32, cx);
}

static int
h_hex_val(char c)
{
	if (c >= '0' && c <= '9') {
		return (int)(c - '0');
	}
	if (c >= 'a' && c <= 'f') {
		return (int)(c - 'a') + 10;
	}
	if (c >= 'A' && c <= 'F') {
		return (int)(c - 'A') + 10;
	}
	return -1;
}

static size_t
h_hex_decode(const char *hex, uint8_t *out, size_t cap)
{
	size_t n = strlen(hex);
	if ((n % 2u) != 0u || n / 2u > cap) {
		return SIZE_MAX;
	}
	for (size_t i = 0; i < n / 2u; i++) {
		int hi = h_hex_val(hex[2u * i]);
		int lo = h_hex_val(hex[2u * i + 1u]);
		if (hi < 0 || lo < 0) {
			return SIZE_MAX;
		}
		out[i] = (uint8_t)(((unsigned int)hi << 4) | (unsigned int)lo);
	}
	return n / 2u;
}

static void
h_hex_encode(const uint8_t *buf, size_t len, char *out)
{
	static const char digits[] = "0123456789abcdef";
	for (size_t i = 0; i < len; i++) {
		out[2u * i] = digits[(buf[i] >> 4) & 0x0fu];
		out[2u * i + 1u] = digits[buf[i] & 0x0fu];
	}
	out[2u * len] = '\0';
}

static void
h_expect_hex(const char *name, const uint8_t *got, size_t len,
    const char *expected)
{
	char hex[129];
	if (len > 64u) {
		h_fail(name);
	}
	h_hex_encode(got, len, hex);
	if (strcmp(hex, expected) != 0) {
		h_fail(name);
	}
}

static const struct ccdigest_info *
h_di_for_alg(crypto_digest_alg_t alg)
{
	switch (alg) {
	case CRYPTO_DIGEST_ALG_MD5:
		return g_crypto_funcs->ccmd5_di;
	case CRYPTO_DIGEST_ALG_SHA1:
		return g_crypto_funcs->ccsha1_di;
	case CRYPTO_DIGEST_ALG_SHA256:
		return g_crypto_funcs->ccsha256_di;
	case CRYPTO_DIGEST_ALG_SHA384:
		return g_crypto_funcs->ccsha384_di;
	case CRYPTO_DIGEST_ALG_SHA512:
		return g_crypto_funcs->ccsha512_di;
	case CRYPTO_DIGEST_ALG_NONE:
	default:
		return NULL;
	}
}

static size_t
h_digest_outlen(crypto_digest_alg_t alg)
{
	const struct ccdigest_info *di = h_di_for_alg(alg);
	return di != NULL ? di->output_size : 0u;
}

static void
h_digest_slot_ccdigest_fn(crypto_digest_alg_t alg, const void *data,
    size_t len, unsigned char *out)
{
	const struct ccdigest_info *di = h_di_for_alg(alg);
	g_crypto_funcs->ccdigest_fn(di, (unsigned long)len, data, out);
}

static void
h_digest_slot_stream_chunked(crypto_digest_alg_t alg, const void *data,
    size_t len, uint64_t seed, size_t fixed_chunk, unsigned char *out)
{
	const struct ccdigest_info *di = h_di_for_alg(alg);
	const uint8_t *bytes = (const uint8_t *)data;
	ccdigest_di_decl(di, tmp);
	g_crypto_funcs->ccdigest_init_fn(di, tmp);
	size_t off = 0u;
	while (off < len) {
		size_t n;
		if (fixed_chunk != 0u) {
			n = fixed_chunk;
		} else {
			seed = seed * 6364136223846793005ULL +
			    1442695040888963407ULL;
			n = (size_t)((seed >> 33) % 197u) + 1u;
		}
		if (n > len - off) {
			n = len - off;
		}
		g_crypto_funcs->ccdigest_update_fn(di, tmp, (unsigned long)n,
		    bytes + off);
		off += n;
	}
	g_crypto_funcs->ccdigest_final_fn(di, tmp, out);
}

static void
h_digest_high_oneshot(crypto_digest_alg_t alg, const void *data,
    size_t len, unsigned char *out)
{
	g_crypto_funcs->digest_fn(alg, data, len, out, 64u);
}

static void
h_digest_high_stream_chunked(crypto_digest_alg_t alg, const void *data,
    size_t len, uint64_t seed, size_t fixed_chunk, unsigned char *out)
{
	const uint8_t *bytes = (const uint8_t *)data;
	size_t csz = g_crypto_funcs->digest_ctx_size_fn(alg);
	unsigned char *ctx = malloc(csz != 0u ? csz : 1u);
	if (ctx == NULL) {
		h_fail("digest ctx malloc");
	}
	g_crypto_funcs->digest_init_fn(alg, ctx, csz);
	size_t off = 0u;
	while (off < len) {
		size_t n;
		if (fixed_chunk != 0u) {
			n = fixed_chunk;
		} else {
			seed = seed * 6364136223846793005ULL +
			    1442695040888963407ULL;
			n = (size_t)((seed >> 33) % 197u) + 1u;
		}
		if (n > len - off) {
			n = len - off;
		}
		g_crypto_funcs->digest_update_fn(alg, ctx, csz,
		    bytes + off, n);
		off += n;
	}
	g_crypto_funcs->digest_final_fn(alg, ctx, csz, out, 64u);
	free(ctx);
}

static void
h_legacy_hash_chunked(crypto_digest_alg_t alg, const void *data,
    size_t len, uint64_t seed, size_t fixed_chunk, unsigned char *out)
{
	const uint8_t *bytes = (const uint8_t *)data;
	size_t off = 0u;

	if (alg == CRYPTO_DIGEST_ALG_MD5) {
		MD5_CTX ctx;
		MD5Init(&ctx);
		while (off < len) {
			size_t n;
			if (fixed_chunk != 0u) {
				n = fixed_chunk;
			} else {
				seed = seed * 6364136223846793005ULL +
				    1442695040888963407ULL;
				n = (size_t)((seed >> 33) % 197u) + 1u;
			}
			if (n > len - off) {
				n = len - off;
			}
			MD5Update(&ctx, bytes + off, (unsigned int)n);
			off += n;
		}
		MD5Final(out, &ctx);
	} else if (alg == CRYPTO_DIGEST_ALG_SHA1) {
		SHA1_CTX ctx;
		SHA1Init(&ctx);
		while (off < len) {
			size_t n;
			if (fixed_chunk != 0u) {
				n = fixed_chunk;
			} else {
				seed = seed * 6364136223846793005ULL +
				    1442695040888963407ULL;
				n = (size_t)((seed >> 33) % 197u) + 1u;
			}
			if (n > len - off) {
				n = len - off;
			}
			SHA1Update(&ctx, bytes + off, n);
			off += n;
		}
		SHA1Final(out, &ctx);
	} else if (alg == CRYPTO_DIGEST_ALG_SHA256) {
		SHA256_CTX ctx;
		SHA256_Init(&ctx);
		while (off < len) {
			size_t n;
			if (fixed_chunk != 0u) {
				n = fixed_chunk;
			} else {
				seed = seed * 6364136223846793005ULL +
				    1442695040888963407ULL;
				n = (size_t)((seed >> 33) % 197u) + 1u;
			}
			if (n > len - off) {
				n = len - off;
			}
			SHA256_Update(&ctx, bytes + off, n);
			off += n;
		}
		SHA256_Final(out, &ctx);
	} else if (alg == CRYPTO_DIGEST_ALG_SHA384) {
		SHA384_CTX ctx;
		SHA384_Init(&ctx);
		while (off < len) {
			size_t n;
			if (fixed_chunk != 0u) {
				n = fixed_chunk;
			} else {
				seed = seed * 6364136223846793005ULL +
				    1442695040888963407ULL;
				n = (size_t)((seed >> 33) % 197u) + 1u;
			}
			if (n > len - off) {
				n = len - off;
			}
			SHA384_Update(&ctx, bytes + off, n);
			off += n;
		}
		SHA384_Final(out, &ctx);
	} else {
		SHA512_CTX ctx;
		SHA512_Init(&ctx);
		while (off < len) {
			size_t n;
			if (fixed_chunk != 0u) {
				n = fixed_chunk;
			} else {
				seed = seed * 6364136223846793005ULL +
				    1442695040888963407ULL;
				n = (size_t)((seed >> 33) % 197u) + 1u;
			}
			if (n > len - off) {
				n = len - off;
			}
			SHA512_Update(&ctx, bytes + off, n);
			off += n;
		}
		SHA512_Final(out, &ctx);
	}
}

static void
h_hmac_direct_stream_chunked(crypto_digest_alg_t alg, const uint8_t *key,
    size_t key_len, const uint8_t *data, size_t data_len, uint64_t seed,
    unsigned char *out)
{
	const struct ccdigest_info *di = h_di_for_alg(alg);
	cchmac_di_decl(di, tmp);
	g_crypto_funcs->cchmac_init_fn(di, tmp, (unsigned long)key_len, key);
	size_t off = 0u;
	while (off < data_len) {
		seed = seed * 6364136223846793005ULL +
		    1442695040888963407ULL;
		size_t n = (size_t)((seed >> 33) % 197u) + 1u;
		if (n > data_len - off) {
			n = data_len - off;
		}
		g_crypto_funcs->cchmac_update_fn(di, tmp,
		    (unsigned long)n, data + off);
		off += n;
	}
	g_crypto_funcs->cchmac_final_fn(di, tmp, out);
}

static void
h_hmac_high_stream_chunked(crypto_digest_alg_t alg, const uint8_t *key,
    size_t key_len, const uint8_t *data, size_t data_len, uint64_t seed,
    unsigned char *out)
{
	size_t csz = g_crypto_funcs->hmac_ctx_size_fn(alg);
	unsigned char *ctx = malloc(csz != 0u ? csz : 1u);
	if (ctx == NULL) {
		h_fail("hmac ctx malloc");
	}
	g_crypto_funcs->hmac_init_fn(alg, ctx, csz, key, key_len);
	size_t off = 0u;
	while (off < data_len) {
		seed = seed * 6364136223846793005ULL +
		    1442695040888963407ULL;
		size_t n = (size_t)((seed >> 33) % 197u) + 1u;
		if (n > data_len - off) {
			n = data_len - off;
		}
		g_crypto_funcs->hmac_update_fn(alg, ctx, csz, data + off, n);
		off += n;
	}
	g_crypto_funcs->hmac_final_generate_fn(alg, ctx, csz, out, 64u);
	free(ctx);
}

static void
h_fail_closed_tests(void)
{
	uint8_t key[32];
	uint8_t out[64];
	uint8_t in[64];
	memset(key, 0x11, sizeof(key));
	memset(in, 0xa5, sizeof(in));
	memset(out, 0x5a, sizeof(out));

	cc_ctx_decl_vla(ccecb_ctx, 512u, ecb_ctx);
	cc_ctx_decl_vla(cccbc_ctx, 64u, cbc_ctx);
	cc_ctx_decl_vla(cccbc_iv, 32u, cbc_iv);
	cc_ctx_decl_vla(ccxts_ctx, 64u, xts_ctx);
	cc_ctx_decl_vla(ccxts_tweak, 32u, xts_tweak);
	cc_ctx_decl_vla(ccgcm_ctx, 64u, gcm_ctx);

	const struct ccmode_ecb *des_ecbs[4] = {
		g_crypto_funcs->ccdes_ecb_encrypt,
		g_crypto_funcs->ccdes_ecb_decrypt,
		g_crypto_funcs->cctdes_ecb_encrypt,
		g_crypto_funcs->cctdes_ecb_decrypt
	};
	for (size_t i = 0; i < 4u; i++) {
		const struct ccmode_ecb *m = des_ecbs[i];
		if (m->size > 512u) {
			h_fail("DES ECB size");
		}
		if (m->init(m, ecb_ctx, 8u, key) == 0) {
			h_fail("DES ECB init not fail-closed");
		}
		uint8_t dst[16];
		memset(dst, 0x33, sizeof(dst));
		if (m->ecb(ecb_ctx, 1u, in, dst) == 0) {
			h_fail("DES ECB ecb not fail-closed");
		}
		if (dst[0] != 0x33u) {
			h_fail("DES ECB ecb wrote output");
		}
	}

	const struct ccmode_cbc *des_cbcs[4] = {
		g_crypto_funcs->ccdes_cbc_encrypt,
		g_crypto_funcs->ccdes_cbc_decrypt,
		g_crypto_funcs->cctdes_cbc_encrypt,
		g_crypto_funcs->cctdes_cbc_decrypt
	};
	for (size_t i = 0; i < 4u; i++) {
		const struct ccmode_cbc *m = des_cbcs[i];
		if (m->init(m, cbc_ctx, 8u, key) == 0) {
			h_fail("DES CBC init not fail-closed");
		}
		uint8_t dst[16];
		memset(dst, 0x44, sizeof(dst));
		if (m->cbc(cbc_ctx, cbc_iv, 1u, in, dst) == 0) {
			h_fail("DES CBC cbc not fail-closed");
		}
		if (dst[0] != 0x44u) {
			h_fail("DES CBC cbc wrote output");
		}
	}

	if (g_crypto_funcs->ccdes_key_is_weak_fn(key, 8u) != 1) {
		h_fail("DES weak key");
	}
	uint8_t parity[5] = { 0x00u, 0x01u, 0x02u, 0x03u, 0x7fu };
	g_crypto_funcs->ccdes_key_set_odd_parity_fn(parity, 5u);
	for (size_t i = 0; i < 5u; i++) {
		unsigned int bits = 0u;
		for (unsigned int b = 0u; b < 8u; b++) {
			bits += (unsigned int)((parity[i] >> b) & 1u);
		}
		if ((bits & 1u) == 0u) {
			h_fail("DES odd parity");
		}
		static const uint8_t low_orig[5] = {
			0x00u, 0x01u, 0x02u, 0x03u, 0x7fu
		};
		if ((parity[i] & 0x7fu) != low_orig[i]) {
			h_fail("DES odd parity low bits");
		}
	}
	if (parity[0] != 0x80u || parity[1] != 0x01u ||
	    parity[2] != 0x02u || parity[3] != 0x83u ||
	    parity[4] != 0x7fu) {
		h_fail("DES odd parity values");
	}

	const struct ccmode_xts *xts_e = g_crypto_funcs->ccaes_xts_encrypt;
	const struct ccmode_xts *xts_d = g_crypto_funcs->ccaes_xts_decrypt;
	if (xts_e->size > 64u || xts_d->size > 64u) {
		h_fail("XTS size");
	}
	if (xts_e->init(xts_e, xts_ctx, 32u, key, key) == 0 ||
	    xts_d->init(xts_d, xts_ctx, 32u, key, key) == 0) {
		h_fail("XTS init not fail-closed");
	}
	xts_e->key_sched(xts_e, xts_ctx, 32u, key, key);
	if (xts_e->set_tweak(xts_ctx, xts_tweak, key) == 0 ||
	    xts_d->set_tweak(xts_ctx, xts_tweak, key) == 0) {
		h_fail("XTS set_tweak not fail-closed");
	}
	uint8_t xts_out[16];
	memset(xts_out, 0x77, sizeof(xts_out));
	void *xts_ret = xts_e->xts(xts_ctx, xts_tweak, 1u, in, xts_out);
	if (xts_ret != (void *)xts_out || xts_out[0] != 0x77u) {
		h_fail("XTS fallback xts modified output");
	}

	const struct ccmode_gcm *gcm_e = g_crypto_funcs->ccaes_gcm_encrypt;
	const struct ccmode_gcm *gcm_d = g_crypto_funcs->ccaes_gcm_decrypt;
	if (gcm_e->init(gcm_e, gcm_ctx, 16u, key) == 0 ||
	    gcm_d->init(gcm_d, gcm_ctx, 16u, key) == 0 ||
	    gcm_e->set_iv(gcm_ctx, 12u, key) == 0 ||
	    gcm_d->set_iv(gcm_ctx, 12u, key) == 0 ||
	    gcm_e->gmac(gcm_ctx, 16u, in) == 0 ||
	    gcm_d->gmac(gcm_ctx, 16u, in) == 0 ||
	    gcm_e->gcm(gcm_ctx, 16u, in, out) == 0 ||
	    gcm_d->gcm(gcm_ctx, 16u, in, out) == 0 ||
	    gcm_e->finalize(gcm_ctx, 16u, out) == 0 ||
	    gcm_d->finalize(gcm_ctx, 16u, out) == 0 ||
	    gcm_e->reset(gcm_ctx) == 0 ||
	    gcm_d->reset(gcm_ctx) == 0 ||
	    g_crypto_funcs->ccgcm_init_with_iv_fn(gcm_e, gcm_ctx, 16u,
	    key, key) == 0 ||
	    g_crypto_funcs->ccgcm_inc_iv_fn(gcm_e, gcm_ctx, out) == 0) {
		h_fail("GCM not fail-closed");
	}

	ccchacha20poly1305_fns_t cfns = g_crypto_funcs->ccchacha20poly1305_fns;
	if (cfns == NULL || cfns->info() != NULL) {
		h_fail("chacha info");
	}
	ccchacha20poly1305_ctx chacha_ctx;
	memset(&chacha_ctx, 0, sizeof(chacha_ctx));
	if (cfns->init(NULL, &chacha_ctx, key) == 0 ||
	    cfns->reset(NULL, &chacha_ctx) == 0 ||
	    cfns->setnonce(NULL, &chacha_ctx, key) == 0 ||
	    cfns->incnonce(NULL, &chacha_ctx, out) == 0 ||
	    cfns->aad(NULL, &chacha_ctx, 16u, in) == 0 ||
	    cfns->encrypt(NULL, &chacha_ctx, 16u, in, out) == 0 ||
	    cfns->finalize(NULL, &chacha_ctx, out) == 0 ||
	    cfns->decrypt(NULL, &chacha_ctx, 16u, in, out) == 0 ||
	    cfns->verify(NULL, &chacha_ctx, in) == 0) {
		h_fail("chacha not fail-closed");
	}

	uint8_t cts_out[16];
	memset(cts_out, 0x66, sizeof(cts_out));
	if (g_crypto_funcs->ccpad_cts3_encrypt_fn(NULL, cbc_ctx, cbc_iv,
	    16u, in, cts_out) != 0u ||
	    g_crypto_funcs->ccpad_cts3_decrypt_fn(NULL, cbc_ctx, cbc_iv,
	    16u, in, cts_out) != 0u ||
	    cts_out[0] != 0x66u) {
		h_fail("CTS3 not fail-closed");
	}

	if (g_crypto_funcs->ccrsa_make_pub_fn(NULL, 1u, in, 1u, in) == 0) {
		h_fail("RSA make_pub not fail-closed");
	}
	bool valid = true;
	if (g_crypto_funcs->ccrsa_verify_pkcs1v15_fn(NULL, in, 32u, in,
	    16u, in, &valid) == 0 || valid) {
		h_fail("RSA verify not fail-closed");
	}
	valid = true;
	if (g_crypto_funcs->ccrsa_verify_pkcs1v15_fn(NULL, in, 32u, in,
	    16u, in, NULL) == 0) {
		h_fail("RSA verify NULL valid");
	}

	int err = 0;
	if (g_crypto_funcs->ccrng_fn(&err) != NULL || err == 0) {
		h_fail("ccrng not fail-closed");
	}
	if (g_crypto_funcs->ccrng_fn(NULL) != NULL) {
		h_fail("ccrng NULL error not fail-closed");
	}
}

static void
h_rng_tests(void)
{
	size_t calls = h_read_frandom_calls;
	size_t bytes = h_read_frandom_bytes;
	uint8_t rnd[64];
	memset(rnd, 0, sizeof(rnd));
	g_crypto_funcs->random_generate_fn(NULL, rnd, sizeof(rnd));
	if (h_read_frandom_calls <= calls ||
	    h_read_frandom_bytes != bytes + sizeof(rnd)) {
		h_fail("RNG bridge counters");
	}
	bool nonzero = false;
	for (size_t i = 0; i < sizeof(rnd); i++) {
		if (rnd[i] != 0u) {
			nonzero = true;
		}
	}
	if (!nonzero) {
		h_fail("RNG bridge nonzero");
	}

	size_t big_len = 70000u;
	uint8_t *big = malloc(big_len);
	if (big == NULL) {
		h_fail("RNG big malloc");
	}
	calls = h_read_frandom_calls;
	bytes = h_read_frandom_bytes;
	g_crypto_funcs->random_generate_fn(NULL, big, big_len);
	if (h_read_frandom_calls != calls + 2u ||
	    h_read_frandom_bytes != bytes + big_len) {
		h_fail("RNG bridge chunking");
	}
	free(big);

	const uint64_t bounds[6] = {
		0u, 1u, 2u, 10u, 1000u, UINT64_MAX
	};
	for (size_t bi = 0; bi < 6u; bi++) {
		uint64_t bound = bounds[bi];
		for (unsigned int j = 0; j < 20u; j++) {
			uint64_t value = 123456789u;
			calls = h_read_frandom_calls;
			g_crypto_funcs->random_uniform_fn(NULL, bound, &value);
			if (bound == 0u) {
				if (value != 0u) {
					h_fail("RNG uniform bound 0");
				}
			} else {
				if (value >= bound) {
					h_fail("RNG uniform range");
				}
				if (h_read_frandom_calls <= calls) {
					h_fail("RNG uniform no read_frandom");
				}
			}
		}
	}

	if (g_crypto_funcs->random_kmem_ctx_size_fn() !=
	    sizeof(uint64_t) ||
	    g_crypto_funcs->random_kmem_ctx_size_fn() >
	    CRYPTO_RANDOM_MAX_CTX_SIZE) {
		h_fail("RNG kmem ctx size");
	}
	uint64_t kmem_ctx = 0u;
	calls = h_read_frandom_calls;
	bytes = h_read_frandom_bytes;
	g_crypto_funcs->random_kmem_init_fn(&kmem_ctx);
	if (h_read_frandom_calls <= calls ||
	    h_read_frandom_bytes != bytes + sizeof(kmem_ctx) ||
	    kmem_ctx == 0u) {
		h_fail("RNG kmem init");
	}
}

static void
h_digest_vector(const char *label, crypto_digest_alg_t alg,
    const void *msg, size_t len, const char *expected)
{
	unsigned char slot_out[64];
	unsigned char stream_out[64];
	unsigned char high_out[64];
	unsigned char high_stream_out[64];
	size_t outlen = h_digest_outlen(alg);

	h_digest_slot_ccdigest_fn(alg, msg, len, slot_out);
	h_expect_hex(label, slot_out, outlen, expected);

	h_digest_slot_stream_chunked(alg, msg, len, 12345u, 7u,
	    stream_out);
	if (memcmp(slot_out, stream_out, outlen) != 0) {
		h_fail(label);
	}
	h_digest_high_oneshot(alg, msg, len, high_out);
	if (memcmp(slot_out, high_out, outlen) != 0) {
		h_fail(label);
	}
	h_digest_high_stream_chunked(alg, msg, len, 12345u, 7u,
	    high_stream_out);
	if (memcmp(slot_out, high_stream_out, outlen) != 0) {
		h_fail(label);
	}
}

static void
h_hmac_vector(const char *label, crypto_digest_alg_t alg,
    const uint8_t *key, size_t key_len, const void *data, size_t data_len,
    const char *expected)
{
	const struct ccdigest_info *di = h_di_for_alg(alg);
	unsigned char direct[64];
	unsigned char stream[64];
	unsigned char high[64];
	unsigned char high_stream[64];
	size_t outlen = di->output_size;

	g_crypto_funcs->cchmac_fn(di, (unsigned long)key_len, key,
	    (unsigned long)data_len, data, direct);
	h_expect_hex(label, direct, outlen, expected);

	h_hmac_direct_stream_chunked(alg, key, key_len,
	    (const uint8_t *)data, data_len, 99u, stream);
	if (memcmp(direct, stream, outlen) != 0) {
		h_fail(label);
	}
	g_crypto_funcs->hmac_generate_fn(alg, key, key_len, data, data_len,
	    high, 64u);
	if (memcmp(direct, high, outlen) != 0) {
		h_fail(label);
	}
	h_hmac_high_stream_chunked(alg, key, key_len,
	    (const uint8_t *)data, data_len, 99u, high_stream);
	if (memcmp(direct, high_stream, outlen) != 0) {
		h_fail(label);
	}
	if (!g_crypto_funcs->hmac_verify_fn(alg, key, key_len, data,
	    data_len, direct, outlen)) {
		h_fail(label);
	}
	unsigned char tampered[64];
	memcpy(tampered, direct, outlen);
	tampered[0] ^= 0x01u;
	if (g_crypto_funcs->hmac_verify_fn(alg, key, key_len, data,
	    data_len, tampered, outlen)) {
		h_fail(label);
	}
	if (g_crypto_funcs->hmac_verify_fn(alg, key, key_len, data,
	    data_len, direct, outlen - 1u)) {
		h_fail(label);
	}

	size_t csz = g_crypto_funcs->hmac_ctx_size_fn(alg);
	unsigned char *ctx = malloc(csz);
	if (ctx == NULL) {
		h_fail(label);
	}
	g_crypto_funcs->hmac_init_fn(alg, ctx, csz, key, key_len);
	g_crypto_funcs->hmac_update_fn(alg, ctx, csz, data, data_len);
	if (!g_crypto_funcs->hmac_final_verify_fn(alg, ctx, csz,
	    direct, outlen)) {
		h_fail(label);
	}
	free(ctx);
	ctx = malloc(csz);
	if (ctx == NULL) {
		h_fail(label);
	}
	g_crypto_funcs->hmac_init_fn(alg, ctx, csz, key, key_len);
	g_crypto_funcs->hmac_update_fn(alg, ctx, csz, data, data_len);
	if (g_crypto_funcs->hmac_final_verify_fn(alg, ctx, csz,
	    tampered, outlen)) {
		h_fail(label);
	}
	free(ctx);
	ctx = malloc(csz);
	if (ctx == NULL) {
		h_fail(label);
	}
	g_crypto_funcs->hmac_init_fn(alg, ctx, csz, key, key_len);
	g_crypto_funcs->hmac_update_fn(alg, ctx, csz, data, data_len);
	if (g_crypto_funcs->hmac_final_verify_fn(alg, ctx, csz,
	    direct, outlen - 1u)) {
		h_fail(label);
	}
	free(ctx);
}

static void
h_selftest_digest(void)
{
	static const char msg_abc[] = "abc";
	static const char msg112[] =
	    "abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmnhijklmno"
	    "ijklmnopjklmnopqklmnopqrlmnopqrsmnopqrstnopqrstu";

	h_digest_vector("MD5 empty", CRYPTO_DIGEST_ALG_MD5, "", 0u,
	    "d41d8cd98f00b204e9800998ecf8427e");
	h_digest_vector("MD5 abc", CRYPTO_DIGEST_ALG_MD5, msg_abc,
	    sizeof(msg_abc) - 1u, "900150983cd24fb0d6963f7d28e17f72");
	h_digest_vector("SHA1 empty", CRYPTO_DIGEST_ALG_SHA1, "", 0u,
	    "da39a3ee5e6b4b0d3255bfef95601890afd80709");
	h_digest_vector("SHA1 abc", CRYPTO_DIGEST_ALG_SHA1, msg_abc,
	    sizeof(msg_abc) - 1u,
	    "a9993e364706816aba3e25717850c26c9cd0d89d");
	h_digest_vector("SHA256 empty", CRYPTO_DIGEST_ALG_SHA256, "", 0u,
	    "e3b0c44298fc1c149afbf4c8996fb924"
	    "27ae41e4649b934ca495991b7852b855");
	h_digest_vector("SHA256 abc", CRYPTO_DIGEST_ALG_SHA256, msg_abc,
	    sizeof(msg_abc) - 1u,
	    "ba7816bf8f01cfea414140de5dae2223"
	    "b00361a396177a9cb410ff61f20015ad");
	h_digest_vector("SHA384 empty", CRYPTO_DIGEST_ALG_SHA384, "", 0u,
	    "38b060a751ac96384cd9327eb1b1e36a21fdb71114be0743"
	    "4c0cc7bf63f6e1da274edebfe76f65fbd51ad2f14898b95b");
	h_digest_vector("SHA384 abc", CRYPTO_DIGEST_ALG_SHA384, msg_abc,
	    sizeof(msg_abc) - 1u,
	    "cb00753f45a35e8bb5a03d699ac65007272c32ab0eded163"
	    "1a8b605a43ff5bed8086072ba1e7cc2358baeca134c825a7");
	h_digest_vector("SHA384 long112", CRYPTO_DIGEST_ALG_SHA384, msg112,
	    sizeof(msg112) - 1u,
	    "09330c33f71147e83d192fc782cd1b4753111b173b3b05d2"
	    "2fa08086e3b0f712fcc7c71a557e2db966c3e9fa91746039");
	h_digest_vector("SHA512 empty", CRYPTO_DIGEST_ALG_SHA512, "", 0u,
	    "cf83e1357eefb8bdf1542850d66d8007d620e4050b5715dc"
	    "83f4a921d36ce9ce47d0d13c5d85f2b0ff8318d2877eec2f"
	    "63b931bd47417a81a538327af927da3e");
	h_digest_vector("SHA512 abc", CRYPTO_DIGEST_ALG_SHA512, msg_abc,
	    sizeof(msg_abc) - 1u,
	    "ddaf35a193617abacc417349ae20413112e6fa4e89a97ea2"
	    "0a9eeee64b55d39a2192992a274fc1a836ba3c23a3feebbd"
	    "454d4423643ce80e2a9ac94fa54ca49f");
	h_digest_vector("SHA512 long112", CRYPTO_DIGEST_ALG_SHA512, msg112,
	    sizeof(msg112) - 1u,
	    "8e959b75dae313da8cf4f72814fc143f8f7779c6eb9f7fa1"
	    "7299aeadb6889018501d289e4900f7e4331b99dec4b5433a"
	    "c7d329eeb6dd26545e96e55b874be909");
}

static void
h_selftest_hmac(void)
{
	uint8_t key[131];
	uint8_t key20[20];
	uint8_t key16[16];
	memset(key, 0xaa, sizeof(key));
	memset(key20, 0x0b, sizeof(key20));
	memset(key16, 0x0b, sizeof(key16));
	static const char msg1[] = "Hi There";
	static const char msg6[] =
	    "Test Using Larger Than Block-Size Key - Hash Key First";

	h_hmac_vector("HMAC SHA256 TC1", CRYPTO_DIGEST_ALG_SHA256,
	    key20, sizeof(key20), msg1, sizeof(msg1) - 1u,
	    "b0344c61d8db38535ca8afceaf0bf12b"
	    "881dc200c9833da726e9376c2e32cff7");
	h_hmac_vector("HMAC SHA256 TC6", CRYPTO_DIGEST_ALG_SHA256,
	    key, sizeof(key), msg6, sizeof(msg6) - 1u,
	    "60e431591ee0b67f0d8a26aacbf5b77f"
	    "8e0bc6213728c5140546040f0ee37f54");
	h_hmac_vector("HMAC SHA512 key20", CRYPTO_DIGEST_ALG_SHA512,
	    key20, sizeof(key20), msg1, sizeof(msg1) - 1u,
	    "87aa7cdea5ef619d4ff0b4241a1d6cb0"
	    "2379f4e2ce4ec2787ad0b30545e17cde"
	    "daa833b7d6b8a702038b274eaea3f4e4"
	    "be9d914eeb61f1702e696c203a126854");
	h_hmac_vector("HMAC MD5 key16", CRYPTO_DIGEST_ALG_MD5,
	    key16, sizeof(key16), msg1, sizeof(msg1) - 1u,
	    "9294727a3638bb1c13f48ef8158bfc9d");
}

static void
h_selftest_aes_vectors(void)
{
	static const char key128[] =
	    "000102030405060708090a0b0c0d0e0f";
	static const char key192[] =
	    "000102030405060708090a0b0c0d0e0f1011121314151617";
	static const char key256[] =
	    "000102030405060708090a0b0c0d0e0f"
	    "101112131415161718191a1b1c1d1e1f";
	static const char pt[] = "00112233445566778899aabbccddeeff";
	static const char ct128[] = "69c4e0d86a7b0430d8cdb78070b4c55a";
	static const char ct192[] = "dda97ca4864cdfe06eaf70a0ec0d7191";
	static const char ct256[] = "8ea2b7ca516745bfeafc49904b496089";

	const char *keys[3] = { key128, key192, key256 };
	const size_t keylens[3] = { 16u, 24u, 32u };
	const char *cts[3] = { ct128, ct192, ct256 };
	const char *names[3] = {
		"AES ECB 128", "AES ECB 192", "AES ECB 256"
	};

	uint8_t pt_bytes[16];
	uint8_t expect_bytes[16];
	memset(pt_bytes, 0, sizeof(pt_bytes));
	if (h_hex_decode(pt, pt_bytes, sizeof(pt_bytes)) != 16u) {
		h_fail("AES selftest pt hex");
	}

	for (size_t ki = 0; ki < 3u; ki++) {
		uint8_t key_bytes[32];
		memset(key_bytes, 0, sizeof(key_bytes));
		if (h_hex_decode(keys[ki], key_bytes, sizeof(key_bytes)) !=
		    keylens[ki]) {
			h_fail(names[ki]);
		}
		if (h_hex_decode(cts[ki], expect_bytes,
		    sizeof(expect_bytes)) != 16u) {
			h_fail(names[ki]);
		}
		cc_ctx_decl_vla(ccecb_ctx, 512u, enc_ctx);
		cc_ctx_decl_vla(ccecb_ctx, 512u, dec_ctx);
		const struct ccmode_ecb *em =
		    g_crypto_funcs->ccaes_ecb_encrypt;
		const struct ccmode_ecb *dm =
		    g_crypto_funcs->ccaes_ecb_decrypt;
		if (em->size > 512u || dm->size > 512u ||
		    em->init(em, enc_ctx, keylens[ki], key_bytes) != 0 ||
		    dm->init(dm, dec_ctx, keylens[ki], key_bytes) != 0) {
			h_fail(names[ki]);
		}
		uint8_t out[16];
		if (em->ecb(enc_ctx, 1u, pt_bytes, out) != 0 ||
		    memcmp(out, expect_bytes, 16u) != 0) {
			h_fail(names[ki]);
		}
		uint8_t back[16];
		if (dm->ecb(dec_ctx, 1u, out, back) != 0 ||
		    memcmp(back, pt_bytes, 16u) != 0) {
			h_fail(names[ki]);
		}

		aes_encrypt_ctx ecx;
		aes_decrypt_ctx dcx;
		memset(&ecx, 0, sizeof(ecx));
		memset(&dcx, 0, sizeof(dcx));
		if (aes_encrypt_key(key_bytes, (int)keylens[ki], &ecx) != 0 ||
		    aes_encrypt(pt_bytes, out, &ecx) != 0 ||
		    memcmp(out, expect_bytes, 16u) != 0 ||
		    aes_decrypt_key(key_bytes, (int)keylens[ki], &dcx) != 0 ||
		    aes_decrypt(out, back, &dcx) != 0 ||
		    memcmp(back, pt_bytes, 16u) != 0) {
			h_fail(names[ki]);
		}
	}

	{
		aes_encrypt_ctx bad_cx;
		memset(&bad_cx, 0, sizeof(bad_cx));
		if (aes_encrypt_key((const unsigned char *)key128, 15,
		    &bad_cx) == 0) {
			h_fail("AES invalid key length");
		}
	}

	static const char cbc_key128[] =
	    "2b7e151628aed2a6abf7158809cf4f3c";
	static const char cbc_key192[] =
	    "8e73b0f7da0e6452c810f32b809079e562f8ead2522c6b7b";
	static const char cbc_key256[] =
	    "603deb1015ca71be2b73aef0857d7781"
	    "1f352c073b6108d72d9810a30914dff4";
	static const char cbc_iv[] =
	    "000102030405060708090a0b0c0d0e0f";
	static const char cbc_pt[] =
	    "6bc1bee22e409f96e93d7e117393172a"
	    "ae2d8a571e03ac9c9eb76fac45af8e51"
	    "30c81c46a35ce411e5fbc1191a0a52ef"
	    "f69f2445df4f9b17ad2b417be66c3710";
	static const char cbc_ct128[] =
	    "7649abac8119b246cee98e9b12e9197d"
	    "5086cb9b507219ee95db113a917678b2"
	    "73bed6b8e3c1743b7116e69e22229516"
	    "3ff1caa1681fac09120eca307586e1a7";
	static const char cbc_ct192[] =
	    "4f021db243bc633d7178183a9fa071e8"
	    "b4d9ada9ad7dedf4e5e738763f69145a"
	    "571b242012fb7ae07fa9baac3df102e0"
	    "08b0e27988598881d920a9e64f5615cd";
	static const char cbc_ct256[] =
	    "f58c4c04d6e5f1ba779eabfb5f7bfbd6"
	    "9cfc4e967edb808d679f777bc6702c7d"
	    "39f23369a9d9bacfa530e26304231461"
	    "b2eb05e2c39be9fcda6c19078c6a9d1b";

	const char *cbc_keys[3] = { cbc_key128, cbc_key192, cbc_key256 };
	const size_t cbc_keylens[3] = { 16u, 24u, 32u };
	const char *cbc_cts[3] = { cbc_ct128, cbc_ct192, cbc_ct256 };
	const char *cbc_names[3] = {
		"AES CBC 128", "AES CBC 192", "AES CBC 256"
	};

	uint8_t iv_bytes[16];
	uint8_t cbc_pt_bytes[64];
	if (h_hex_decode(cbc_iv, iv_bytes, sizeof(iv_bytes)) != 16u ||
	    h_hex_decode(cbc_pt, cbc_pt_bytes, sizeof(cbc_pt_bytes)) != 64u) {
		h_fail("AES CBC vector hex");
	}
	for (size_t ki = 0; ki < 3u; ki++) {
		uint8_t key_bytes[32];
		uint8_t expect[64];
		memset(key_bytes, 0, sizeof(key_bytes));
		if (h_hex_decode(cbc_keys[ki], key_bytes,
		    sizeof(key_bytes)) != cbc_keylens[ki] ||
		    h_hex_decode(cbc_cts[ki], expect, sizeof(expect)) != 64u) {
			h_fail(cbc_names[ki]);
		}
		aes_encrypt_ctx ecx;
		aes_decrypt_ctx dcx;
		memset(&ecx, 0, sizeof(ecx));
		memset(&dcx, 0, sizeof(dcx));
		uint8_t out[64];
		uint8_t back[64];
		if (aes_encrypt_key(key_bytes, (int)cbc_keylens[ki], &ecx) != 0 ||
		    aes_encrypt_cbc(cbc_pt_bytes, iv_bytes, 4u, out, &ecx) != 0 ||
		    memcmp(out, expect, 64u) != 0) {
			h_fail(cbc_names[ki]);
		}
		if (aes_decrypt_key(key_bytes, (int)cbc_keylens[ki], &dcx) != 0 ||
		    aes_decrypt_cbc(out, iv_bytes, 4u, back, &dcx) != 0 ||
		    memcmp(back, cbc_pt_bytes, 64u) != 0) {
			h_fail(cbc_names[ki]);
		}
		memcpy(out, cbc_pt_bytes, sizeof(out));
		if (aes_encrypt_key(key_bytes, (int)cbc_keylens[ki], &ecx) != 0 ||
		    aes_encrypt_cbc(out, iv_bytes, 4u, out, &ecx) != 0 ||
		    memcmp(out, expect, 64u) != 0) {
			h_fail(cbc_names[ki]);
		}
		if (aes_decrypt_key(key_bytes, (int)cbc_keylens[ki], &dcx) != 0 ||
		    aes_decrypt_cbc(out, iv_bytes, 4u, out, &dcx) != 0 ||
		    memcmp(out, cbc_pt_bytes, 64u) != 0) {
			h_fail(cbc_names[ki]);
		}
	}

	static const char ctr_counter[] =
	    "f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff";
	static const char ctr_ct128[] =
	    "874d6191b620e3261bef6864990db6ce"
	    "9806f66b7970fdff8617187bb9fffdff"
	    "5ae4df3edbd5d35e5b4f09020db03eab"
	    "1e031dda2fbe03d1792170a0f3009cee";
	static const char ctr_ct256[] =
	    "601ec313775789a5b7a7f504bbf3d228"
	    "f443e3ca4d62b59aca84e990cacaf5c5"
	    "2b0930daa23de94ce87017ba2d84988d"
	    "dfc9c58db67aada613c2dd08457941a6";

	const char *ctr_keys[2] = { cbc_key128, cbc_key256 };
	const size_t ctr_keylens[2] = { 16u, 32u };
	const char *ctr_cts[2] = { ctr_ct128, ctr_ct256 };
	const char *ctr_names[2] = { "AES CTR 128", "AES CTR 256" };
	uint8_t counter_bytes[16];
	if (h_hex_decode(ctr_counter, counter_bytes,
	    sizeof(counter_bytes)) != 16u) {
		h_fail("AES CTR vector hex");
	}
	const struct ccmode_ctr *ctr_mode = g_crypto_funcs->ccaes_ctr_crypt;
	for (size_t ki = 0; ki < 2u; ki++) {
		uint8_t key_bytes[32];
		uint8_t expect[64];
		memset(key_bytes, 0, sizeof(key_bytes));
		if (h_hex_decode(ctr_keys[ki], key_bytes,
		    sizeof(key_bytes)) != ctr_keylens[ki] ||
		    h_hex_decode(ctr_cts[ki], expect, sizeof(expect)) != 64u) {
			h_fail(ctr_names[ki]);
		}
		ccctr_ctx_decl(ctr_mode->size, ctr_ctx);
		size_t ctx_bytes = cc_ctx_n(ccctr_ctx, ctr_mode->size) *
		    sizeof(ccctr_ctx);
		if (ctr_mode->size > ctx_bytes) {
			h_fail(ctr_names[ki]);
		}
		if (ctr_mode->init(ctr_mode, ctr_ctx, ctr_keylens[ki],
		    key_bytes, counter_bytes) != 0) {
			h_fail(ctr_names[ki]);
		}
		uint8_t out[64];
		if (ctr_mode->ctr(ctr_ctx, 64u, cbc_pt_bytes, out) != 0 ||
		    memcmp(out, expect, 64u) != 0) {
			h_fail(ctr_names[ki]);
		}
		if (ctr_mode->init(ctr_mode, ctr_ctx, ctr_keylens[ki],
		    key_bytes, counter_bytes) != 0) {
			h_fail(ctr_names[ki]);
		}
		uint8_t split_out[64];
		size_t offsets[6] = { 0u, 1u, 16u, 17u, 25u, 64u };
		for (size_t si = 0; si + 1u < 6u; si++) {
			size_t chunk = offsets[si + 1u] - offsets[si];
			if (ctr_mode->ctr(ctr_ctx, chunk,
			    cbc_pt_bytes + offsets[si],
			    split_out + offsets[si]) != 0) {
				h_fail(ctr_names[ki]);
			}
		}
		if (memcmp(split_out, expect, 64u) != 0) {
			h_fail(ctr_names[ki]);
		}
		if (ctr_mode->init(ctr_mode, ctr_ctx, ctr_keylens[ki],
		    key_bytes, counter_bytes) != 0 ||
		    ctr_mode->setctr(ctr_mode, ctr_ctx, counter_bytes) != 0 ||
		    ctr_mode->ctr(ctr_ctx, 64u, cbc_pt_bytes, out) != 0 ||
		    memcmp(out, expect, 64u) != 0) {
			h_fail(ctr_names[ki]);
		}
	}
}

static void
h_slot_tests(void)
{
	if (g_crypto_funcs == NULL) {
		h_fail("registration table NULL");
	}
	const unsigned char *raw = (const unsigned char *)(const void *)
	    g_crypto_funcs;
	for (size_t i = 0; i < 56u; i++) {
		const void *slot = NULL;
		memcpy(&slot, raw + 8u * i, sizeof(slot));
		if (slot == NULL) {
			h_fail("NULL function table slot");
		}
	}

	const struct ccdigest_info *dis[5] = {
		g_crypto_funcs->ccmd5_di,
		g_crypto_funcs->ccsha1_di,
		g_crypto_funcs->ccsha256_di,
		g_crypto_funcs->ccsha384_di,
		g_crypto_funcs->ccsha512_di
	};
	const size_t expected_sizes[5] = { 92u, 96u, 108u, 204u, 204u };
	for (size_t i = 0; i < 5u; i++) {
		if (dis[i] == NULL || dis[i]->compress == NULL ||
		    dis[i]->final == NULL || dis[i]->initial_state == NULL ||
		    dis[i]->oid == NULL || dis[i]->oid_size == 0u ||
		    ccdigest_di_size(dis[i]) != expected_sizes[i]) {
			h_fail("digest info slots");
		}
	}
	if (ccdigest_di_size(dis[2]) > sizeof(SHA256_CTX) ||
	    ccdigest_di_size(dis[3]) > sizeof(SHA384_CTX) ||
	    ccdigest_di_size(dis[4]) > sizeof(SHA512_CTX)) {
		h_fail("digest context size fit");
	}

	const struct ccmode_ecb *ecbs[4] = {
		g_crypto_funcs->ccaes_ecb_encrypt,
		g_crypto_funcs->ccaes_ecb_decrypt,
		g_crypto_funcs->ccdes_ecb_encrypt,
		g_crypto_funcs->ccdes_ecb_decrypt
	};
	(void)ecbs;
	const struct ccmode_cbc *cbcs[6] = {
		g_crypto_funcs->ccaes_cbc_encrypt,
		g_crypto_funcs->ccaes_cbc_decrypt,
		g_crypto_funcs->ccdes_cbc_encrypt,
		g_crypto_funcs->ccdes_cbc_decrypt,
		g_crypto_funcs->cctdes_cbc_encrypt,
		g_crypto_funcs->cctdes_cbc_decrypt
	};
	for (size_t i = 0; i < 6u; i++) {
		if (cbcs[i]->init == NULL || cbcs[i]->cbc == NULL) {
			h_fail("cbc mode slots");
		}
	}
	const struct ccmode_ecb *tdes[2] = {
		g_crypto_funcs->cctdes_ecb_encrypt,
		g_crypto_funcs->cctdes_ecb_decrypt
	};
	for (size_t i = 0; i < 2u; i++) {
		if (tdes[i]->init == NULL || tdes[i]->ecb == NULL ||
		    tdes[i]->roundkey == NULL) {
			h_fail("tdes mode slots");
		}
	}
	if (g_crypto_funcs->ccaes_ecb_encrypt->init == NULL ||
	    g_crypto_funcs->ccaes_ecb_encrypt->ecb == NULL ||
	    g_crypto_funcs->ccaes_ecb_encrypt->roundkey == NULL ||
	    g_crypto_funcs->ccaes_ecb_decrypt->init == NULL ||
	    g_crypto_funcs->ccaes_ecb_decrypt->ecb == NULL ||
	    g_crypto_funcs->ccaes_ecb_decrypt->roundkey == NULL) {
		h_fail("aes ecb mode slots");
	}
	const struct ccmode_ctr *ctr = g_crypto_funcs->ccaes_ctr_crypt;
	if (ctr->init == NULL || ctr->setctr == NULL || ctr->ctr == NULL) {
		h_fail("aes ctr mode slots");
	}
	const struct ccmode_xts *xtses[2] = {
		g_crypto_funcs->ccaes_xts_encrypt,
		g_crypto_funcs->ccaes_xts_decrypt
	};
	for (size_t i = 0; i < 2u; i++) {
		if (xtses[i]->init == NULL || xtses[i]->key_sched == NULL ||
		    xtses[i]->set_tweak == NULL || xtses[i]->xts == NULL) {
			h_fail("aes xts mode slots");
		}
	}
	const struct ccmode_gcm *gcms[2] = {
		g_crypto_funcs->ccaes_gcm_encrypt,
		g_crypto_funcs->ccaes_gcm_decrypt
	};
	for (size_t i = 0; i < 2u; i++) {
		if (gcms[i]->init == NULL || gcms[i]->set_iv == NULL ||
		    gcms[i]->gmac == NULL || gcms[i]->gcm == NULL ||
		    gcms[i]->finalize == NULL || gcms[i]->reset == NULL) {
			h_fail("aes gcm mode slots");
		}
	}
	ccchacha20poly1305_fns_t cf = g_crypto_funcs->ccchacha20poly1305_fns;
	if (cf == NULL || cf->info == NULL || cf->init == NULL ||
	    cf->reset == NULL || cf->setnonce == NULL ||
	    cf->incnonce == NULL || cf->aad == NULL ||
	    cf->encrypt == NULL || cf->finalize == NULL ||
	    cf->decrypt == NULL || cf->verify == NULL) {
		h_fail("chacha slots");
	}

	if (g_crypto_funcs->digest_ctx_size_fn(CRYPTO_DIGEST_ALG_NONE) != 0u ||
	    g_crypto_funcs->hmac_ctx_size_fn(CRYPTO_DIGEST_ALG_NONE) != 0u) {
		h_fail("none alg ctx size");
	}
	unsigned char dummy_out[64];
	g_crypto_funcs->digest_fn(CRYPTO_DIGEST_ALG_NONE, "", 0u,
	    dummy_out, sizeof(dummy_out));
	g_crypto_funcs->hmac_generate_fn(CRYPTO_DIGEST_ALG_NONE, "", 0u,
	    "", 0u, dummy_out, sizeof(dummy_out));
	if (g_crypto_funcs->hmac_verify_fn(CRYPTO_DIGEST_ALG_NONE, "",
	    0u, "", 0u, dummy_out, 0u)) {
		h_fail("none alg hmac verify");
	}

	crypto_functions_t saved = g_crypto_funcs;
	int before = h_register_calls;
	raphael_crypto_runtime_startup(NULL);
	if (g_crypto_funcs != saved || h_register_calls <= before) {
		h_fail("startup registration idempotence");
	}
}

static void
h_selftest_all(void)
{
	h_slot_tests();
	h_selftest_digest();
	h_selftest_hmac();
	h_selftest_aes_vectors();
	h_rng_tests();
	h_fail_closed_tests();
	printf("SELFTEST OK\n");
	fflush(stdout);
}

static int
h_cmd_cross_digest(const char *path)
{
	FILE *fp = fopen(path, "r");
	if (fp == NULL) {
		perror("open");
		return 2;
	}
	const size_t line_cap = 1048576u;
	char *line = malloc(line_cap);
	uint8_t *buf = malloc(1u);
	size_t cap = 1u;
	if (line == NULL || buf == NULL) {
		h_fail("cross digest malloc");
	}
	static const crypto_digest_alg_t algs[5] = {
		CRYPTO_DIGEST_ALG_MD5,
		CRYPTO_DIGEST_ALG_SHA1,
		CRYPTO_DIGEST_ALG_SHA256,
		CRYPTO_DIGEST_ALG_SHA384,
		CRYPTO_DIGEST_ALG_SHA512
	};
	static const char *alg_names[5] = {
		"md5", "sha1", "sha256", "sha384", "sha512"
	};
	static const size_t split_sizes[12] = {
		1u, 7u, 55u, 56u, 63u, 64u, 65u, 119u, 120u, 127u, 128u, 129u
	};
	size_t idx = 0u;
	while (fgets(line, (int)line_cap, fp) != NULL) {
		size_t l = strlen(line);
		while (l > 0u && (line[l - 1u] == '\n' ||
		    line[l - 1u] == '\r')) {
			line[--l] = '\0';
		}
		if (l == 0u) {
			continue;
		}
		char *sp = strchr(line, ' ');
		if (sp == NULL) {
			h_fail("cross digest line");
		}
		*sp = '\0';
		unsigned long long seed_ull = strtoull(line, NULL, 10);
		uint64_t seed = (uint64_t)seed_ull;
		char *hex = sp + 1;
		size_t len = 0u;
		if (strcmp(hex, "-") != 0) {
			size_t hexlen = strlen(hex);
			len = hexlen / 2u;
			if ((hexlen % 2u) != 0u) {
				h_fail("cross digest hex");
			}
			if (len > cap) {
				buf = realloc(buf, len);
				if (buf == NULL) {
					h_fail("cross digest realloc");
				}
				cap = len;
			}
			if (h_hex_decode(hex, buf, cap) != len) {
				h_fail("cross digest decode");
			}
		}
		for (size_t ai = 0; ai < 5u; ai++) {
			crypto_digest_alg_t alg = algs[ai];
			size_t outlen = h_digest_outlen(alg);
			unsigned char ref[64];
			unsigned char tmp[64];
			memset(ref, 0, sizeof(ref));
			memset(tmp, 0, sizeof(tmp));
			h_digest_slot_ccdigest_fn(alg, buf, len, ref);
			h_digest_high_oneshot(alg, buf, len, tmp);
			if (memcmp(ref, tmp, outlen) != 0) {
				h_fail("cross digest high oneshot");
			}
			h_digest_slot_stream_chunked(alg, buf, len, seed, 0u,
			    tmp);
			if (memcmp(ref, tmp, outlen) != 0) {
				h_fail("cross digest slot stream");
			}
			h_digest_high_stream_chunked(alg, buf, len, seed, 0u,
			    tmp);
			if (memcmp(ref, tmp, outlen) != 0) {
				h_fail("cross digest high stream");
			}
			h_legacy_hash_chunked(alg, buf, len, seed, 0u, tmp);
			if (memcmp(ref, tmp, outlen) != 0) {
				h_fail("cross digest legacy stream");
			}
			for (size_t si = 0; si < 12u; si++) {
				size_t chunk = split_sizes[si];
				if (len > 4096u && chunk != 64u &&
				    chunk != 128u) {
					continue;
				}
				h_digest_slot_stream_chunked(alg, buf, len,
				    0u, chunk, tmp);
				if (memcmp(ref, tmp, outlen) != 0) {
					h_fail("cross digest slot split");
				}
				h_legacy_hash_chunked(alg, buf, len, 0u, chunk,
				    tmp);
				if (memcmp(ref, tmp, outlen) != 0) {
					h_fail("cross digest legacy split");
				}
			}
			char hexout[129];
			h_hex_encode(ref, outlen, hexout);
			printf("H %zu %s %s\n", idx, alg_names[ai], hexout);
		}
		idx++;
	}
	free(line);
	free(buf);
	fclose(fp);
	return 0;
}

static int
h_cmd_cross_hmac(const char *path)
{
	FILE *fp = fopen(path, "r");
	if (fp == NULL) {
		perror("open");
		return 2;
	}
	const size_t line_cap = 1048576u;
	char *line = malloc(line_cap);
	if (line == NULL) {
		h_fail("cross hmac malloc");
	}
	static const crypto_digest_alg_t algs[5] = {
		CRYPTO_DIGEST_ALG_MD5,
		CRYPTO_DIGEST_ALG_SHA1,
		CRYPTO_DIGEST_ALG_SHA256,
		CRYPTO_DIGEST_ALG_SHA384,
		CRYPTO_DIGEST_ALG_SHA512
	};
	static const char *alg_names[5] = {
		"md5", "sha1", "sha256", "sha384", "sha512"
	};
	size_t idx = 0u;
	while (fgets(line, (int)line_cap, fp) != NULL) {
		size_t l = strlen(line);
		while (l > 0u && (line[l - 1u] == '\n' ||
		    line[l - 1u] == '\r')) {
			line[--l] = '\0';
		}
		if (l == 0u) {
			continue;
		}
		char *sp1 = strchr(line, ' ');
		if (sp1 == NULL) {
			h_fail("cross hmac line");
		}
		*sp1 = '\0';
		char *sp2 = strchr(sp1 + 1, ' ');
		if (sp2 == NULL) {
			h_fail("cross hmac line");
		}
		*sp2 = '\0';
		uint64_t seed = (uint64_t)strtoull(line, NULL, 10);
		const char *key_hex = sp1 + 1;
		const char *data_hex = sp2 + 1;
		size_t key_len = 0u;
		size_t data_len = 0u;
		uint8_t *key = malloc(1u);
		uint8_t *data = malloc(1u);
		if (key == NULL || data == NULL) {
			h_fail("cross hmac malloc");
		}
		if (strcmp(key_hex, "-") != 0) {
			key_len = strlen(key_hex) / 2u;
			free(key);
			key = malloc(key_len != 0u ? key_len : 1u);
			if (key == NULL ||
			    (strlen(key_hex) % 2u) != 0u ||
			    h_hex_decode(key_hex, key, key_len) != key_len) {
				h_fail("cross hmac key hex");
			}
		}
		if (strcmp(data_hex, "-") != 0) {
			data_len = strlen(data_hex) / 2u;
			free(data);
			data = malloc(data_len != 0u ? data_len : 1u);
			if (data == NULL ||
			    (strlen(data_hex) % 2u) != 0u ||
			    h_hex_decode(data_hex, data, data_len) !=
			    data_len) {
				h_fail("cross hmac data hex");
			}
		}
		for (size_t ai = 0; ai < 5u; ai++) {
			crypto_digest_alg_t alg = algs[ai];
			const struct ccdigest_info *di = h_di_for_alg(alg);
			size_t outlen = di->output_size;
			unsigned char ref[64];
			unsigned char tmp[64];
			memset(ref, 0, sizeof(ref));
			memset(tmp, 0, sizeof(tmp));
			g_crypto_funcs->cchmac_fn(di,
			    (unsigned long)key_len, key,
			    (unsigned long)data_len, data, ref);
			h_hmac_direct_stream_chunked(alg, key, key_len,
			    data, data_len, seed, tmp);
			if (memcmp(ref, tmp, outlen) != 0) {
				h_fail("cross hmac direct stream");
			}
			g_crypto_funcs->hmac_generate_fn(alg, key, key_len,
			    data, data_len, tmp, 64u);
			if (memcmp(ref, tmp, outlen) != 0) {
				h_fail("cross hmac high generate");
			}
			h_hmac_high_stream_chunked(alg, key, key_len, data,
			    data_len, seed, tmp);
			if (memcmp(ref, tmp, outlen) != 0) {
				h_fail("cross hmac high stream");
			}
			if (!g_crypto_funcs->hmac_verify_fn(alg, key,
			    key_len, data, data_len, ref, outlen)) {
				h_fail("cross hmac verify true");
			}
			unsigned char tag[64];
			memcpy(tag, ref, outlen);
			tag[0] ^= 0x80u;
			if (g_crypto_funcs->hmac_verify_fn(alg, key,
			    key_len, data, data_len, tag, outlen)) {
				h_fail("cross hmac verify tampered");
			}
			if (g_crypto_funcs->hmac_verify_fn(alg, key,
			    key_len, data, data_len, ref, outlen - 1u)) {
				h_fail("cross hmac verify short tag");
			}

			size_t csz = g_crypto_funcs->hmac_ctx_size_fn(alg);
			for (unsigned int mode = 0; mode < 3u; mode++) {
				unsigned char *ctx = malloc(csz);
				if (ctx == NULL) {
					h_fail("cross hmac ctx malloc");
				}
				g_crypto_funcs->hmac_init_fn(alg, ctx, csz,
				    key, key_len);
				size_t off = 0u;
				uint64_t s = seed;
				while (off < data_len) {
					s = s * 6364136223846793005ULL +
					    1442695040888963407ULL;
					size_t n = (size_t)((s >> 33) %
					    197u) + 1u;
					if (n > data_len - off) {
						n = data_len - off;
					}
					g_crypto_funcs->hmac_update_fn(alg,
					    ctx, csz, data + off, n);
					off += n;
				}
				bool ok;
				if (mode == 0u) {
					ok = g_crypto_funcs->
					    hmac_final_verify_fn(alg, ctx, csz,
					    ref, outlen);
				} else if (mode == 1u) {
					ok = g_crypto_funcs->
					    hmac_final_verify_fn(alg, ctx, csz,
					    tag, outlen);
				} else {
					ok = g_crypto_funcs->
					    hmac_final_verify_fn(alg, ctx, csz,
					    ref, outlen - 1u);
				}
				free(ctx);
				if (mode == 0u && !ok) {
					h_fail("cross hmac final verify true");
				}
				if (mode != 0u && ok) {
					h_fail("cross hmac final verify false");
				}
			}
			char hexout[129];
			h_hex_encode(ref, outlen, hexout);
			printf("M %zu %s %s\n", idx, alg_names[ai], hexout);
		}
		free(key);
		free(data);
		idx++;
	}
	free(line);
	fclose(fp);
	return 0;
}

int
main(int argc, char **argv)
{
	if (argc < 2) {
		return 2;
	}
	if (g_crypto_funcs == NULL) {
		raphael_crypto_runtime_startup(NULL);
	}
	if (g_crypto_funcs == NULL) {
		h_fail("startup registration");
	}
	if (strcmp(argv[1], "selftest") == 0) {
		h_selftest_all();
		return 0;
	}
	if (argc == 3 && strcmp(argv[1], "cross_digest") == 0) {
		return h_cmd_cross_digest(argv[2]);
	}
	if (argc == 3 && strcmp(argv[1], "cross_hmac") == 0) {
		return h_cmd_cross_hmac(argv[2]);
	}
	return 2;
}
"""


def _extract_source() -> str:
    patch_text = PATCH_PATH.read_text(encoding="utf-8")
    lines = patch_text.splitlines()
    start_marker = f"diff --git a/{RUNTIME_REL} b/{RUNTIME_REL}"
    lines = patch_text.splitlines()
    collecting = False
    out = []
    for line in lines:
        if line.startswith("diff --git "):
            if line == start_marker:
                collecting = True
                continue
            if collecting:
                break
        if not collecting:
            continue
        if line.startswith("+++ ") or line.startswith("--- "):
            continue
        if line.startswith("@@"):
            continue
        if line.startswith("+"):
            out.append(line[1:])
    return "\n".join(out) + "\n"


def _compile_harness(workdir: pathlib.Path, source_text: str,
                     extra_flags: list[str]) -> pathlib.Path:
    include_dir = workdir / "include"
    include_dir.mkdir(parents=True)
    for rel, content in HEADERS.items():
        path = include_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (workdir / "harness.c").write_text(HARNESS_C, encoding="utf-8")
    (workdir / "raphael_crypto_runtime.c").write_text(source_text,
                                                       encoding="utf-8")
    exe = workdir / "harness"
    cp = subprocess.run(
        [*STRICT_FLAGS, *extra_flags, "-I", str(include_dir),
         str(workdir / "harness.c"), "-o", str(exe)],
        capture_output=True, text=True, timeout=180,
    )
    if cp.returncode != 0:
        raise AssertionError(
            f"clang failed ({cp.returncode}):\n{cp.stdout}\n{cp.stderr}"
        )
    return exe


def _pattern(length: int, seed: int) -> bytes:
    return bytes((seed + i * 29 + (i >> 3)) & 0xFF for i in range(length))


class CryptoRuntimePatchTests(unittest.TestCase):
    def test_patch_contract_and_source_extraction(self) -> None:
        self.assertTrue(PATCH_PATH.is_file())
        self.assertTrue(LICENSE_PATH.is_file())
        self.assertIn("SPDX-License-Identifier: APSL-2.0",
                      LICENSE_PATH.read_text(encoding="utf-8"))
        patch_text = PATCH_PATH.read_text(encoding="utf-8")
        diff_headers = [
            line for line in patch_text.splitlines()
            if line.startswith("diff --git ")
        ]
        self.assertEqual(diff_headers, [
            f"diff --git a/{CONF_REL} b/{CONF_REL}",
            f"diff --git a/{RUNTIME_REL} b/{RUNTIME_REL}",
        ])
        source = _extract_source()
        self.assertTrue(source.strip())
        self.assertIn("#define RAPHAEL_AES_BLOCK_SIZE", source)
        self.assertIn("STARTUP(CODESIGNING", source)
        self.assertIn("register_crypto_functions(", source)
        self.assertIn("read_frandom", source)
        self.assertNotIn("read_random(", source)
        self.assertIn("static const struct crypto_functions raphael_crypto_table",
                      source)
        self.assertNotIn("__startup_const", source)
        self.assertNotIn("__startup_data", source)

        conf_lines = [
            line for line in patch_text.splitlines()
            if line.startswith("+libkern/crypto/raphael_crypto_runtime.c")
        ]
        self.assertEqual(conf_lines,
                         ["+libkern/crypto/raphael_crypto_runtime.c\t\tstandard"])
        self.assertIn(" libkern/crypto/corecrypto_sha2.c\t\tstandard",
                      patch_text)

        series = [
            line.strip()
            for line in SERIES_PATH.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(series, EXPECTED_SERIES)

    def test_strict_compile_selftest_both_aliasing_modes(self) -> None:
        source = _extract_source()
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            for idx, extra in enumerate((["-fno-strict-aliasing"], [])):
                work = base / f"build{idx}"
                work.mkdir()
                exe = _compile_harness(work, source, extra)
                cp = subprocess.run([str(exe), "selftest"],
                                    capture_output=True, text=True,
                                    timeout=120)
                self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
                self.assertIn("SELFTEST OK", cp.stdout)

    def test_hashlib_and_hmac_cross_vectors(self) -> None:
        source = _extract_source()
        algs = ["md5", "sha1", "sha256", "sha384", "sha512"]
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            exe = _compile_harness(base / "build", source,
                                   ["-fno-strict-aliasing"])

            digest_records = []
            fixed_lengths = [
                0, 1, 2, 3, 55, 56, 57, 63, 64, 65, 111, 112, 119, 120,
                127, 128, 129, 1000, 4096, 65536, 131073,
            ]
            for idx, length in enumerate(fixed_lengths):
                digest_records.append(_pattern(length, idx * 17 + 3))
            rng = random.Random(0x5EED1234)
            for idx in range(30):
                if idx == 28:
                    length = 140000
                elif idx == 29:
                    length = 131073
                else:
                    length = rng.randrange(0, 2048)
                digest_records.append(rng.randbytes(length))

            digest_path = base / "digest_vectors.txt"
            lines = []
            for idx, data in enumerate(digest_records):
                seed = (0x9E3779B9 * (idx + 1)) & 0xFFFFFFFF
                hex_data = "-" if not data else data.hex()
                lines.append(f"{seed} {hex_data}")
            digest_path.write_text("\n".join(lines) + "\n",
                                   encoding="utf-8")
            cp = subprocess.run([str(exe), "cross_digest", str(digest_path)],
                                capture_output=True, text=True, timeout=300)
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            got = {}
            for line in cp.stdout.splitlines():
                if not line.startswith("H "):
                    continue
                _, idx_s, alg, digest_hex = line.split()
                got[(int(idx_s), alg)] = digest_hex
            self.assertEqual(len(got), len(digest_records) * len(algs))
            for idx, data in enumerate(digest_records):
                for alg in algs:
                    expected = hashlib.new(alg, data).hexdigest()
                    self.assertEqual(got[(idx, alg)], expected,
                                     f"{alg} record {idx} len {len(data)}")

            hmac_records = []
            key_lengths = [0, 1, 16, 20, 64, 65, 128, 129, 200]
            data_lengths = [0, 1, 55, 64, 111, 128, 1000]
            serial = 0
            for key_len in key_lengths:
                for data_len in data_lengths:
                    key = _pattern(key_len, serial * 11 + 5)
                    data = _pattern(data_len, serial * 23 + 9)
                    hmac_records.append((key, data))
                    serial += 1
            for idx in range(15):
                rng2 = random.Random(0xA11CE + idx)
                key_len = rng2.choice(key_lengths)
                data_len = rng2.choice(data_lengths + [222, 333])
                hmac_records.append((rng2.randbytes(key_len),
                                     rng2.randbytes(data_len)))

            hmac_path = base / "hmac_vectors.txt"
            lines = []
            for idx, (key, data) in enumerate(hmac_records):
                seed = (0x85EBCA6B * (idx + 1)) & 0xFFFFFFFF
                key_hex = "-" if not key else key.hex()
                data_hex = "-" if not data else data.hex()
                lines.append(f"{seed} {key_hex} {data_hex}")
            hmac_path.write_text("\n".join(lines) + "\n",
                                 encoding="utf-8")
            cp = subprocess.run([str(exe), "cross_hmac", str(hmac_path)],
                                capture_output=True, text=True, timeout=300)
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            got = {}
            for line in cp.stdout.splitlines():
                if not line.startswith("M "):
                    continue
                _, idx_s, alg, digest_hex = line.split()
                got[(int(idx_s), alg)] = digest_hex
            self.assertEqual(len(got), len(hmac_records) * len(algs))
            for idx, (key, data) in enumerate(hmac_records):
                for alg in algs:
                    expected = hmac.new(key, data, alg).hexdigest()
                    self.assertEqual(got[(idx, alg)], expected,
                                     f"hmac {alg} record {idx}")

    def test_mutation_negative_cases(self) -> None:
        source = _extract_source()
        mutations = [
            (
                "sha1_iv",
                "static const uint32_t raphael_sha1_initial_state[5] = {\n"
                "\t0x67452301u,",
                "static const uint32_t raphael_sha1_initial_state[5] = {\n"
                "\t0x67452302u,",
                "FAIL: SHA1",
            ),
            (
                "sha1_length_endian",
                "\tmemset(data + num, 0, 56u - num);\n"
                "\traphael_store64_be(data + 56u, bitlen);\n"
                "\tdi->compress(raphael_ctx_state(tmp), 1u, data);\n\n"
                "\tuint32_t h[5];",
                "\tmemset(data + num, 0, 56u - num);\n"
                "\traphael_store64_le(data + 56u, bitlen);\n"
                "\tdi->compress(raphael_ctx_state(tmp), 1u, data);\n\n"
                "\tuint32_t h[5];",
                "FAIL: SHA1 abc",
            ),
            (
                "aes_cbc_decrypt_iv",
                "\t\t\tdst_block[i] = (uint8_t)(plain[i] ^ iv_bytes[i]);",
                "\t\t\tdst_block[i] = plain[i];",
                "FAIL: AES CBC",
            ),
            (
                "rng_bridge",
                "\t\tread_frandom(out, chunk);",
                "\t\tmemset(out, 0, (size_t)chunk);",
                "FAIL: RNG bridge",
            ),
        ]
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            for idx, (name, old, new, marker) in enumerate(mutations):
                self.assertEqual(source.count(old), 1, name)
                mutated = source.replace(old, new)
                work = base / name
                work.mkdir()
                exe = _compile_harness(work, mutated,
                                       ["-fno-strict-aliasing"])
                cp = subprocess.run([str(exe), "selftest"],
                                    capture_output=True, text=True,
                                    timeout=120)
                self.assertNotEqual(cp.returncode, 0,
                                    f"{name} mutation survived")
                output = cp.stdout + cp.stderr
                self.assertIn(marker, output, f"{name}: {output}")
            self.assertGreaterEqual(len(mutations), 4)


if __name__ == "__main__":
    unittest.main()
