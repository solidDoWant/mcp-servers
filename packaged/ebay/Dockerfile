# eBay's own MCP server, which speaks only stdio, behind supergateway, which
# serves it as Streamable HTTP at /mcp on port 8080 (gateway.json).
# package.json names the exact versions; package-lock.json pins the rest.
# patches/ holds fixes to eBay's server that eBay hasn't released yet
# (README.md, "Patches").

# The build stage only unpacks JavaScript, so it runs on the build machine
# and asks npm for the target platform's optional packages: no emulation.
FROM --platform=$BUILDPLATFORM mirror.gcr.io/library/node:24.24.0-trixie-slim@sha256:696012ce8fdf5dfaf5e4e65cfbfc0acb868dc62011226adcfb22e7f1b5e89cf7 AS build
ARG TARGETARCH
WORKDIR /app
COPY package.json package-lock.json ./
RUN case "$TARGETARCH" in \
		amd64) cpu=x64 ;; \
		arm64) cpu=arm64 ;; \
		*) echo "unsupported platform: $TARGETARCH" >&2; exit 1 ;; \
	esac \
	&& npm ci --omit=dev --ignore-scripts --no-audit --no-fund --os=linux --cpu="$cpu"

# Apply the patches to eBay's published code. A patch that no longer applies,
# or that the upstream already contains, fails the build: check whether the
# new upstream version still needs it, and drop it if not.
COPY patches ./patches
RUN apt-get update \
	&& apt-get install -y --no-install-recommends patch \
	&& rm -rf /var/lib/apt/lists/* \
	&& for p in patches/*.patch; do \
		patch -d node_modules/@ebay/npm-public-api-mcp -p1 --forward --batch <"$p" || exit 1; \
	done

FROM gcr.io/distroless/nodejs24-debian13:nonroot@sha256:5fdb66b60fd1637afb585b529db7d4a3c58df77d6deecae93e6fb918844497fe
WORKDIR /app
COPY --from=build /app/node_modules ./node_modules
COPY gateway.json ./
# The eBay server reads its keys from the .env file in its working
# directory, which gateway.json sets to this folder: mount the Secret here.
ENV EBAY_SETTINGS_DIR=/var/run/secrets/ebay
EXPOSE 8080
CMD ["/app/node_modules/supergateway/dist/index.js", "--config", "/app/gateway.json"]
