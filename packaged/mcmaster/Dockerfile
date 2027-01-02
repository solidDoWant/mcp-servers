# frk2/mcmaster-cli, a McMaster-Carr library, behind our own MCP server
# (server.py). requirements.txt pins every Python package by hash; the library
# isn't published to PyPI, so it is added by commit.

FROM mirror.gcr.io/library/python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright PYTHONPATH=/app PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt ./
# Playwright's bundled Node needs libatomic1. The browser is only used to obtain McMaster's session cookies.
RUN pip install --no-cache-dir --require-hashes -r requirements.txt \
	&& apt-get update \
	&& apt-get install -y --no-install-recommends libatomic1 \
	&& playwright install --with-deps --only-shell chromium \
	&& rm -rf /var/lib/apt/lists/*
ADD https://github.com/frk2/mcmaster-cli.git#ca077fdbf18e875ed433a2371cef903e22c5479f /upstream
RUN cp -r /upstream/src/mcmaster /upstream/LICENSE /app/ && rm -rf /upstream
COPY server.py test_server.py ./
ENV HOME=/tmp XDG_CACHE_HOME=/tmp
USER 65532:65532
EXPOSE 8080
CMD ["python", "/app/server.py"]
