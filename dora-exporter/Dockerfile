FROM python:3.12-slim

# gh, pinned and checked: dora.py --gather calls it.
ARG GH_VERSION=2.107.0
ARG GH_SHA256_amd64=3ff57ee1d323cf8ccb836f8fa4e59b9490aec0ebf596478e90f2ddd796bbb270
ARG GH_SHA256_arm64=2aa49071b5cc4665ae6f3af7d513f874fa9a648daf0aa4107f0630444ffbca1f
# dora.py, unchanged from cto-powersuit at a pinned commit (plugins/sdlc/skills/dora-metrics).
ARG DORA_COMMIT=6a344e7aaa7cca95278cfce2a424bb19b41beb0d
ARG DORA_SHA256=ed662900238647fd422fe8b8e008c36262acfa68852746a6e284519ae4b7a3da
ARG TARGETARCH

WORKDIR /app
RUN set -eu; \
    arch="${TARGETARCH:-$(dpkg --print-architecture)}"; \
    case "$arch" in amd64) sum="$GH_SHA256_amd64" ;; arm64) sum="$GH_SHA256_arm64" ;; *) echo "no gh checksum for $arch" >&2; exit 1 ;; esac; \
    dir="gh_${GH_VERSION}_linux_${arch}"; \
    python -c "import sys, urllib.request as u; [u.urlretrieve(a, b) for a, b in zip(sys.argv[1::2], sys.argv[2::2])]" \
      "https://github.com/cli/cli/releases/download/v${GH_VERSION}/${dir}.tar.gz" gh.tar.gz \
      "https://raw.githubusercontent.com/uncovertechtalent/cto-powersuit/${DORA_COMMIT}/plugins/sdlc/skills/dora-metrics/dora.py" dora.py; \
    printf '%s  %s\n' "$sum" gh.tar.gz "$DORA_SHA256" dora.py | sha256sum -c -; \
    tar -xzf gh.tar.gz "$dir/bin/gh"; \
    mv "$dir/bin/gh" /usr/local/bin/gh; \
    rm -r gh.tar.gz "$dir"

COPY exporter.py .
COPY causes ./causes
# /data keeps the last good values; a new named volume takes this ownership
RUN mkdir /data && chown nobody /data
# gh writes its config under HOME, and nobody has none
ENV HOME=/tmp GH_NO_UPDATE_NOTIFIER=1 GH_PROMPT_DISABLED=1
USER nobody
EXPOSE 9203
CMD ["python", "exporter.py"]
