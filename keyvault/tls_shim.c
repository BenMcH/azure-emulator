/*
 * Tiny runtime loader around the system OpenSSL libssl. It only forwards calls
 * to OpenSSL; all TLS protocol, certificate and crypto work stays in OpenSSL.
 *
 * The socket is non-blocking, so every operation performs one attempt and
 * reports WANT_READ / WANT_WRITE back to the caller's event loop instead of
 * spinning on the file descriptor.
 */
#include <dlfcn.h>
#include <errno.h>
#include <signal.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

typedef struct ssl_ctx_st SSL_CTX;
typedef struct ssl_st SSL;

/* Status codes shared with tls.blood / server.blood. */
#define KV_TLS_WANT_READ (-1)
#define KV_TLS_WANT_WRITE (-2)
#define KV_TLS_FAILED (-3)

typedef struct {
    const void *(*TLS_server_method)(void);
    SSL_CTX *(*SSL_CTX_new)(const void *);
    void (*SSL_CTX_free)(SSL_CTX *);
    long (*SSL_CTX_ctrl)(SSL_CTX *, int, long, void *);
    int (*SSL_CTX_use_certificate_chain_file)(SSL_CTX *, const char *);
    int (*SSL_CTX_use_PrivateKey_file)(SSL_CTX *, const char *, int);
    int (*SSL_CTX_check_private_key)(const SSL_CTX *);
    SSL *(*SSL_new)(SSL_CTX *);
    void (*SSL_free)(SSL *);
    int (*SSL_set_fd)(SSL *, int);
    int (*SSL_accept)(SSL *);
    int (*SSL_read)(SSL *, void *, int);
    int (*SSL_write)(SSL *, const void *, int);
    int (*SSL_shutdown)(SSL *);
    int (*SSL_get_error)(const SSL *, int);
} KvTlsApi;

static KvTlsApi kv;
static int kv_state;

static int kv_tls_init(void) {
    if (kv_state > 0) return 1;
    if (kv_state < 0) return 0;
    kv_state = -1;
    void *lib = dlopen("libssl.so.4", RTLD_NOW | RTLD_GLOBAL);
    if (!lib) lib = dlopen("libssl.so.3", RTLD_NOW | RTLD_GLOBAL);
    if (!lib) lib = dlopen("libssl.so.1.1", RTLD_NOW | RTLD_GLOBAL);
    if (!lib) lib = dlopen("libssl.so", RTLD_NOW | RTLD_GLOBAL);
    if (!lib) return 0;
#define KV_SYM(field, sym)                                                     \
    do {                                                                       \
        *(void **)(&kv.field) = dlsym(lib, sym);                               \
        if (!kv.field) return 0;                                               \
    } while (0)
    KV_SYM(TLS_server_method, "TLS_server_method");
    KV_SYM(SSL_CTX_new, "SSL_CTX_new");
    KV_SYM(SSL_CTX_free, "SSL_CTX_free");
    KV_SYM(SSL_CTX_ctrl, "SSL_CTX_ctrl");
    KV_SYM(SSL_CTX_use_certificate_chain_file,
           "SSL_CTX_use_certificate_chain_file");
    KV_SYM(SSL_CTX_use_PrivateKey_file, "SSL_CTX_use_PrivateKey_file");
    KV_SYM(SSL_CTX_check_private_key, "SSL_CTX_check_private_key");
    KV_SYM(SSL_new, "SSL_new");
    KV_SYM(SSL_free, "SSL_free");
    KV_SYM(SSL_set_fd, "SSL_set_fd");
    KV_SYM(SSL_accept, "SSL_accept");
    KV_SYM(SSL_read, "SSL_read");
    KV_SYM(SSL_write, "SSL_write");
    KV_SYM(SSL_shutdown, "SSL_shutdown");
    KV_SYM(SSL_get_error, "SSL_get_error");
#undef KV_SYM
    signal(SIGPIPE, SIG_IGN);
    kv_state = 1;
    return 1;
}

static char *kv_dup_cstr(const unsigned char *s, size_t n) {
    char *out = (char *)malloc(n + 1);
    if (!out) return NULL;
    if (n > 0 && s) memcpy(out, s, n);
    out[n] = '\0';
    return out;
}

void *kv_tls_ctx_new(const unsigned char *cert, size_t cert_len,
                     const unsigned char *key, size_t key_len) {
    if (!kv_tls_init()) return NULL;
    char *cert_path = kv_dup_cstr(cert, cert_len);
    char *key_path = kv_dup_cstr(key, key_len);
    if (!cert_path || !key_path) {
        free(cert_path);
        free(key_path);
        return NULL;
    }
    SSL_CTX *ctx = kv.SSL_CTX_new(kv.TLS_server_method());
    if (!ctx) {
        free(cert_path);
        free(key_path);
        return NULL;
    }
    /* SSL_CTRL_SET_MIN_PROTO_VERSION, TLS1_2_VERSION */
    if (kv.SSL_CTX_ctrl(ctx, 123, 0x0303L, NULL) != 1L ||
        /* SSL_FILETYPE_PEM */
        kv.SSL_CTX_use_certificate_chain_file(ctx, cert_path) != 1 ||
        kv.SSL_CTX_use_PrivateKey_file(ctx, key_path, 1) != 1 ||
        kv.SSL_CTX_check_private_key(ctx) != 1) {
        kv.SSL_CTX_free(ctx);
        free(cert_path);
        free(key_path);
        return NULL;
    }
    free(cert_path);
    free(key_path);
    return ctx;
}

void kv_tls_ctx_free(void *ctx) {
    if (ctx) kv.SSL_CTX_free((SSL_CTX *)ctx);
}

void *kv_tls_new(void *ctx, int fd) {
    if (!ctx || !kv_tls_init()) return NULL;
    SSL *ssl = kv.SSL_new((SSL_CTX *)ctx);
    if (!ssl) return NULL;
    if (kv.SSL_set_fd(ssl, fd) != 1) {
        kv.SSL_free(ssl);
        return NULL;
    }
    return ssl;
}

int kv_tls_accept(void *ssl) {
    if (!ssl) return KV_TLS_FAILED;
    errno = 0;
    int r = kv.SSL_accept((SSL *)ssl);
    if (r == 1) return 1;
    int e = kv.SSL_get_error((SSL *)ssl, r);
    if (e == 2) return KV_TLS_WANT_READ;
    if (e == 3) return KV_TLS_WANT_WRITE;
    if (e == 5 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR))
        return KV_TLS_WANT_READ;
    return KV_TLS_FAILED;
}

int kv_tls_read(void *ssl, unsigned char *buf, size_t len) {
    if (!ssl || !buf || len == 0) return KV_TLS_FAILED;
    int cap = len > 0x7fffffffU ? 0x7fffffff : (int)len;
    errno = 0;
    int r = kv.SSL_read((SSL *)ssl, buf, cap);
    if (r > 0) return r;
    int e = kv.SSL_get_error((SSL *)ssl, r);
    if (e == 2) return KV_TLS_WANT_READ;
    if (e == 3) return KV_TLS_WANT_WRITE;
    if (e == 6) return 0; /* SSL_ERROR_ZERO_RETURN: clean close_notify */
    if (e == 5) {
        if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)
            return KV_TLS_WANT_READ;
        if (r == 0) return 0; /* peer closed without close_notify */
    }
    return KV_TLS_FAILED;
}

int kv_tls_write(void *ssl, const unsigned char *buf, size_t len) {
    if (!ssl || (len > 0 && !buf)) return KV_TLS_FAILED;
    if (len == 0) return 0;
    int cap = len > 0x7fffffffU ? 0x7fffffff : (int)len;
    errno = 0;
    int r = kv.SSL_write((SSL *)ssl, buf, cap);
    if (r > 0) return r;
    int e = kv.SSL_get_error((SSL *)ssl, r);
    if (e == 2) return KV_TLS_WANT_READ;
    if (e == 3) return KV_TLS_WANT_WRITE;
    if (e == 5) {
        if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)
            return KV_TLS_WANT_WRITE;
    }
    return KV_TLS_FAILED;
}

void kv_tls_shutdown(void *ssl) {
    if (ssl) (void)kv.SSL_shutdown((SSL *)ssl);
}

void kv_tls_free(void *ssl) {
    if (ssl) kv.SSL_free((SSL *)ssl);
}
