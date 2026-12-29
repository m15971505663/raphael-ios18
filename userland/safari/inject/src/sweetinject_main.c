/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#if !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

#include "macho_inject_core.h"

#include <errno.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#define MAX_INPUT_BYTES (64u * 1024u * 1024u)

struct file_buffer {
	uint8_t *data;
	size_t len;
	mode_t mode;
};

static void
usage(FILE *out)
{
	fprintf(out,
	    "usage:\n"
	    "  sweetinject inject --input <macho> --output <macho> "
	    "--dylib <install-name> --ldid <path> --identifier <id> "
	    "--entitlements <plist>\n"
	    "  sweetinject check --input <macho> --dylib <install-name> "
	    "[--identifier <id>]\n");
}

static int
read_regular_file(const char *path, struct file_buffer *out)
{
	struct stat st;
	int fd;
	uint8_t *data;
	size_t done = 0;

	if (path == NULL || out == NULL)
		return -1;
	memset(out, 0, sizeof(*out));
	if (lstat(path, &st) != 0 || !S_ISREG(st.st_mode) ||
	    st.st_size <= 0 || (uint64_t)st.st_size > MAX_INPUT_BYTES) {
		return -1;
	}
	fd = open(path, O_RDONLY);
	if (fd < 0)
		return -1;
	data = (uint8_t *)malloc((size_t)st.st_size);
	if (data == NULL) {
		close(fd);
		return -1;
	}
	while (done < (size_t)st.st_size) {
		ssize_t n = read(fd, data + done, (size_t)st.st_size - done);

		if (n < 0) {
			if (errno == EINTR)
				continue;
			free(data);
			close(fd);
			return -1;
		}
		if (n == 0)
			break;
		done += (size_t)n;
	}
	close(fd);
	if (done != (size_t)st.st_size) {
		free(data);
		return -1;
	}
	out->data = data;
	out->len = done;
	out->mode = st.st_mode & 0777;
	return 0;
}

static int
write_all(int fd, const uint8_t *data, size_t len)
{
	size_t done = 0;

	while (done < len) {
		ssize_t n = write(fd, data + done, len - done);

		if (n < 0) {
			if (errno == EINTR)
				continue;
			return -1;
		}
		if (n == 0)
			return -1;
		done += (size_t)n;
	}
	return 0;
}

static char *
make_temp_path(const char *output_path)
{
	const char *slash = strrchr(output_path, '/');
	const char suffix[] = ".sweetinject-XXXXXX";
	size_t dir_len;
	size_t total;
	char *path;

	if (slash == NULL) {
		dir_len = 1;
	} else if (slash == output_path) {
		dir_len = 1;
	} else {
		dir_len = (size_t)(slash - output_path);
	}
	total = dir_len + 1u + sizeof(suffix) - 1u + 1u;
	path = (char *)malloc(total);
	if (path == NULL)
		return NULL;
	if (slash == NULL) {
		path[0] = '.';
	} else if (slash == output_path) {
		path[0] = '/';
	} else {
		memcpy(path, output_path, dir_len);
	}
	path[dir_len] = '/';
	memcpy(path + dir_len + 1u, suffix, sizeof(suffix));
	return path;
}

static int
validate_entitlements_file(const char *path)
{
	struct file_buffer ent;
	size_t i = 0;
	bool binary_plist;
	bool xml_plist;

	if (read_regular_file(path, &ent) != 0)
		return -1;
	binary_plist = ent.len >= 8u && memcmp(ent.data, "bplist00", 8u) == 0;
	while (i < ent.len && (ent.data[i] == ' ' || ent.data[i] == '\t' ||
	    ent.data[i] == '\r' || ent.data[i] == '\n'))
		i++;
	xml_plist = i < ent.len && ent.data[i] == '<';
	free(ent.data);
	return (binary_plist || xml_plist) ? 0 : -1;
}

static int
run_ldid(const char *ldid_path, const char *identifier,
    const char *entitlements_path, const char *target_path)
{
	char *identifier_arg;
	char *entitlements_arg;
	char *argv[6];
	size_t id_len;
	size_t ent_len;
	struct stat st;
	pid_t pid;
	int status = 0;
	int rc;

	if (lstat(ldid_path, &st) != 0 || !S_ISREG(st.st_mode) ||
	    access(ldid_path, X_OK) != 0)
		return -1;
	id_len = strlen(identifier);
	ent_len = strlen(entitlements_path);
	identifier_arg = (char *)malloc(id_len + 3u);
	entitlements_arg = (char *)malloc(ent_len + 3u);
	if (identifier_arg == NULL || entitlements_arg == NULL) {
		free(identifier_arg);
		free(entitlements_arg);
		return -1;
	}
	snprintf(identifier_arg, id_len + 3u, "-I%s", identifier);
	snprintf(entitlements_arg, ent_len + 3u, "-S%s", entitlements_path);
	argv[0] = (char *)ldid_path;
	argv[1] = "-Cadhoc";
	argv[2] = identifier_arg;
	argv[3] = entitlements_arg;
	argv[4] = (char *)target_path;
	argv[5] = NULL;
	pid = fork();
	if (pid < 0) {
		free(identifier_arg);
		free(entitlements_arg);
		return -1;
	}
	if (pid == 0) {
		execv(ldid_path, argv);
		_exit(127);
	}
	do {
		rc = waitpid(pid, &status, 0);
	} while (rc < 0 && errno == EINTR);
	free(identifier_arg);
	free(entitlements_arg);
	if (rc != pid)
		return -1;
	if (!WIFEXITED(status) || WEXITSTATUS(status) != 0)
		return -1;
	return 0;
}

static bool
same_existing_file(const char *path_a, const char *path_b)
{
	struct stat a;
	struct stat b;

	if (stat(path_a, &a) != 0 || stat(path_b, &b) != 0)
		return false;
	return a.st_dev == b.st_dev && a.st_ino == b.st_ino;
}

struct inject_options {
	const char *input;
	const char *output;
	const char *dylib;
	const char *ldid;
	const char *identifier;
	const char *entitlements;
};

static int
parse_inject_options(int argc, char **argv, struct inject_options *opts)
{
	int i;

	memset(opts, 0, sizeof(*opts));
	for (i = 2; i < argc; i += 2) {
		const char *flag = argv[i];
		const char *value;

		if (i + 1 >= argc)
			return -1;
		value = argv[i + 1];
		if (value[0] == '\0')
			return -1;
		if (strcmp(flag, "--input") == 0) {
			if (opts->input != NULL)
				return -1;
			opts->input = value;
		} else if (strcmp(flag, "--output") == 0) {
			if (opts->output != NULL)
				return -1;
			opts->output = value;
		} else if (strcmp(flag, "--dylib") == 0) {
			if (opts->dylib != NULL)
				return -1;
			opts->dylib = value;
		} else if (strcmp(flag, "--ldid") == 0) {
			if (opts->ldid != NULL)
				return -1;
			opts->ldid = value;
		} else if (strcmp(flag, "--identifier") == 0) {
			if (opts->identifier != NULL)
				return -1;
			opts->identifier = value;
		} else if (strcmp(flag, "--entitlements") == 0) {
			if (opts->entitlements != NULL)
				return -1;
			opts->entitlements = value;
		} else {
			return -1;
		}
	}
	if (opts->input == NULL || opts->output == NULL ||
	    opts->dylib == NULL || opts->ldid == NULL ||
	    opts->identifier == NULL || opts->entitlements == NULL)
		return -1;
	return 0;
}

static int
cmd_inject(int argc, char **argv)
{
	struct inject_options opts;
	struct file_buffer input;
	struct file_buffer signed_file;
	struct macho_inject_info info;
	enum macho_inject_error err = MACHO_INJECT_OK;
	char *temp_path = NULL;
	int temp_fd = -1;
	int rc = 1;
	mode_t mode;

	if (parse_inject_options(argc, argv, &opts) != 0) {
		fprintf(stderr, "sweetinject: invalid or missing inject options\n");
		usage(stderr);
		return 2;
	}
	if (!macho_inject_dylib_path_valid(opts.dylib)) {
		fprintf(stderr, "sweetinject: invalid --dylib install name\n");
		return 2;
	}
	if (!macho_inject_identifier_valid(opts.identifier)) {
		fprintf(stderr, "sweetinject: invalid --identifier\n");
		return 2;
	}
	if (validate_entitlements_file(opts.entitlements) != 0) {
		fprintf(stderr, "sweetinject: --entitlements is missing, empty or not a plist\n");
		return 2;
	}
	if (strcmp(opts.input, opts.output) == 0 ||
	    same_existing_file(opts.input, opts.output)) {
		fprintf(stderr, "sweetinject: --output must differ from --input\n");
		return 2;
	}
	if (read_regular_file(opts.input, &input) != 0) {
		fprintf(stderr, "sweetinject: cannot read input Mach-O\n");
		return 3;
	}
	if (macho_inject_dylib(input.data, input.len, opts.dylib, &info,
	    &err) != 0) {
		fprintf(stderr, "sweetinject: injection failed: %s\n",
		    macho_inject_error_string(err));
		free(input.data);
		return 3;
	}
	temp_path = make_temp_path(opts.output);
	if (temp_path == NULL) {
		free(input.data);
		return 6;
	}
	temp_fd = mkstemp(temp_path);
	if (temp_fd < 0) {
		fprintf(stderr, "sweetinject: cannot create output staging file\n");
		goto out;
	}
	mode = input.mode != 0 ? input.mode : 0755;
	if (fchmod(temp_fd, mode) != 0) {
		fprintf(stderr, "sweetinject: cannot set staging file mode\n");
		goto out;
	}
	if (write_all(temp_fd, input.data, input.len) != 0) {
		fprintf(stderr, "sweetinject: cannot write staging file\n");
		goto out;
	}
	if (close(temp_fd) != 0) {
		temp_fd = -1;
		fprintf(stderr, "sweetinject: cannot close staging file\n");
		goto out;
	}
	temp_fd = -1;
	free(input.data);
	input.data = NULL;
	if (run_ldid(opts.ldid, opts.identifier, opts.entitlements,
	    temp_path) != 0) {
		fprintf(stderr, "sweetinject: ldid -Cadhoc signing failed\n");
		rc = 4;
		goto out;
	}
	if (read_regular_file(temp_path, &signed_file) != 0) {
		fprintf(stderr, "sweetinject: cannot read signed staging file\n");
		rc = 5;
		goto out;
	}
	if (macho_verify_dylib(signed_file.data, signed_file.len, opts.dylib,
	    &err) != 0) {
		fprintf(stderr, "sweetinject: signed output injection check failed: %s\n",
		    macho_inject_error_string(err));
		free(signed_file.data);
		rc = 5;
		goto out;
	}
	if (macho_verify_adhoc_signature(signed_file.data, signed_file.len,
	    opts.identifier, true, &err) != 0) {
		fprintf(stderr, "sweetinject: signed output signature check failed: %s\n",
		    macho_inject_error_string(err));
		free(signed_file.data);
		rc = 5;
		goto out;
	}
	free(signed_file.data);
	if (rename(temp_path, opts.output) != 0) {
		fprintf(stderr, "sweetinject: cannot publish output file\n");
		rc = 6;
		goto out;
	}
	free(temp_path);
	temp_path = NULL;
	printf("sweetinject: injected %s into %s (signed %s)\n", opts.dylib,
	    opts.output, opts.identifier);
	return 0;

out:
	if (temp_fd >= 0)
		close(temp_fd);
	free(input.data);
	if (temp_path != NULL) {
		unlink(temp_path);
		free(temp_path);
	}
	return rc;
}

static int
cmd_check(int argc, char **argv)
{
	const char *input_path = NULL;
	const char *dylib_path = NULL;
	const char *identifier = NULL;
	struct file_buffer input;
	enum macho_inject_error err = MACHO_INJECT_OK;
	int i;

	for (i = 2; i < argc; i += 2) {
		const char *flag = argv[i];
		const char *value;

		if (i + 1 >= argc || argv[i + 1][0] == '\0')
			return 2;
		value = argv[i + 1];
		if (strcmp(flag, "--input") == 0) {
			if (input_path != NULL)
				return 2;
			input_path = value;
		} else if (strcmp(flag, "--dylib") == 0) {
			if (dylib_path != NULL)
				return 2;
			dylib_path = value;
		} else if (strcmp(flag, "--identifier") == 0) {
			if (identifier != NULL)
				return 2;
			identifier = value;
		} else {
			return 2;
		}
	}
	if (input_path == NULL || dylib_path == NULL)
		return 2;
	if (!macho_inject_dylib_path_valid(dylib_path) ||
	    (identifier != NULL && !macho_inject_identifier_valid(identifier))) {
		fprintf(stderr, "sweetinject: invalid check arguments\n");
		return 2;
	}
	if (read_regular_file(input_path, &input) != 0) {
		fprintf(stderr, "sweetinject: cannot read input Mach-O\n");
		return 3;
	}
	if (macho_verify_dylib(input.data, input.len, dylib_path, &err) != 0) {
		fprintf(stderr, "sweetinject: check failed: %s\n",
		    macho_inject_error_string(err));
		free(input.data);
		return 3;
	}
	if (macho_verify_adhoc_signature(input.data, input.len, identifier,
	    false, &err) != 0) {
		fprintf(stderr, "sweetinject: signature check failed: %s\n",
		    macho_inject_error_string(err));
		free(input.data);
		return 3;
	}
	free(input.data);
	printf("sweetinject: check OK (%s present, adhoc signature valid)\n",
	    dylib_path);
	return 0;
}

int
main(int argc, char **argv)
{
	if (argc == 2 && (strcmp(argv[1], "--help") == 0 ||
	    strcmp(argv[1], "-h") == 0)) {
		usage(stdout);
		return 0;
	}
	if (argc < 2) {
		usage(stderr);
		return 2;
	}
	if (strcmp(argv[1], "inject") == 0)
		return cmd_inject(argc, argv);
	if (strcmp(argv[1], "check") == 0)
		return cmd_check(argc, argv);
	usage(stderr);
	return 2;
}
