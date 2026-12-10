#!/usr/bin/env bash
# Build one server's image for linux/amd64 and arm64, and push it to
# ghcr.io/soliddowant/mcp-<server>:<version> when PUSH is true. Otherwise it
# only checks that the image builds. Servers in servers/ build with ko;
# packaged upstream servers in packaged/ build from their Dockerfile.
# Usage: scripts/image.sh <server> <version> <push: true|false>
set -euo pipefail

server="${1:?usage: image.sh <server> <version> <push>}"
version="${2:?usage: image.sh <server> <version> <push>}"
push="${3:?usage: image.sh <server> <version> <push>}"

if [[ ! -d "servers/$server" && ! -d "packaged/$server" ]]; then
	echo "no server named $server (see servers/ and packaged/)" >&2
	exit 1
fi

if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]]; then
	echo "version must be semver without a leading v, not $version" >&2
	exit 1
fi

repo="ghcr.io/soliddowant/mcp-$server"

if [[ -d "packaged/$server" ]]; then
	# A builder of its own, because Docker's default one can't always build
	# for two platforms. Its BuildKit image comes from Google's Docker Hub
	# mirror, not Docker Hub.
	builder=mcp-servers
	if ! docker buildx inspect "$builder" >/dev/null 2>&1; then
		docker buildx create --name "$builder" --driver docker-container \
			--driver-opt image=mirror.gcr.io/moby/buildkit:v0.35.2@sha256:806a47f64ca083ba5729962932a9a5221cce2caf09948e20e671161835091f0c >/dev/null
	fi

	# shellcheck disable=SC2054 # the commas are in --platform's value
	args=(
		build "packaged/$server"
		--builder "$builder"
		--platform linux/amd64,linux/arm64
		--tag "$repo:$version"
		--label "org.opencontainers.image.source=https://github.com/solidDoWant/mcp-servers"
		--label "org.opencontainers.image.version=$version"
		--label "org.opencontainers.image.title=mcp-$server"
	)

	if [[ "$push" == "true" ]]; then
		mkdir -p build
		docker buildx "${args[@]}" --push --metadata-file "build/$server-metadata.json" >&2
		# The pushed reference, as ko prints it: the release notes use it.
		printf '%s@%s\n' "$repo:$version" "$(jq -r '."containerimage.digest"' "build/$server-metadata.json")"
	else
		docker buildx "${args[@]}"
	fi
	exit 0
fi

# ko passes GOFLAGS through to go build. The version has no spaces, so it
# fits in one flag.
export GOFLAGS="-trimpath -ldflags=-X=main.version=$version"
export KO_DOCKER_REPO="$repo"

# shellcheck disable=SC2054 # the commas are in --platform's value
args=(
	build "./servers/$server"
	--bare
	--tags "$version"
	--platform linux/amd64,linux/arm64
	--image-label "org.opencontainers.image.source=https://github.com/solidDoWant/mcp-servers"
	--image-label "org.opencontainers.image.version=$version"
	--image-label "org.opencontainers.image.title=mcp-$server"
)

if [[ "$push" == "true" ]]; then
	ko "${args[@]}"
else
	# Builds both platforms and assembles the image without saving it: ko
	# can't write a multi-platform image to a tarball. Use
	# `ko build --local --platform linux/amd64 ./servers/<name>` to load one
	# into Docker.
	ko "${args[@]}" --push=false
fi
