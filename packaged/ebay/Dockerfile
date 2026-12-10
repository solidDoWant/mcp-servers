# eBay's own MCP server, which speaks only stdio, behind supergateway, which
# serves it as Streamable HTTP at /mcp on port 8080 (gateway.json).
# package.json names the exact versions; package-lock.json pins the rest.

# The build stage only unpacks JavaScript, so it runs on the build machine
# and asks npm for the target platform's optional packages: no emulation.
FROM --platform=$BUILDPLATFORM mirror.gcr.io/library/node:24.23.0-trixie-slim@sha256:83079001d4ca6bf276035aa1c7b819b9542fc87a858a4fdc52ccc014bbf92143 AS build
ARG TARGETARCH
WORKDIR /app
COPY package.json package-lock.json ./
RUN case "$TARGETARCH" in \
		amd64) cpu=x64 ;; \
		arm64) cpu=arm64 ;; \
		*) echo "unsupported platform: $TARGETARCH" >&2; exit 1 ;; \
	esac \
	&& npm ci --omit=dev --ignore-scripts --no-audit --no-fund --os=linux --cpu="$cpu"

FROM gcr.io/distroless/nodejs24-debian13:nonroot@sha256:5fdb66b60fd1637afb585b529db7d4a3c58df77d6deecae93e6fb918844497fe
WORKDIR /app
COPY --from=build /app/node_modules ./node_modules
COPY gateway.json ./
# The eBay server reads its keys from the .env file in its working
# directory, which gateway.json sets to this folder: mount the Secret here.
ENV EBAY_SETTINGS_DIR=/var/run/secrets/ebay
EXPOSE 8080
CMD ["/app/node_modules/supergateway/dist/index.js", "--config", "/app/gateway.json"]
