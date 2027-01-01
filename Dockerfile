# "python" leaves out Rust cells, which makes the installation smaller and faster.
ARG NOTEBOOKS=rust

# Everything that runs in the end is copied with --chmod. Otherwise the files keep the rights that they
# have here, and with a strict umask only their owner could read them, who doesn't exist in the image.

FROM node:22-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
COPY notebooks/in_app/maps.json /notebooks/in_app/
RUN npm run build

# The Rust compiler and the crates for Rust cells, all built here, because cells have no network.
FROM rust:1.100-slim-trixie AS rust
RUN rustup component add rust-src
WORKDIR /opt/rust
COPY notebooks/rust/licences.sh ./
COPY notebooks/rust/runner runner
RUN cargo fetch --locked --manifest-path runner/Cargo.toml \
 && evcxr="$(echo "$CARGO_HOME"/registry/src/*/evcxr-*/src/eval_context.rs)" \
 && sed -i -f runner/evcxr.sed "$evcxr" \
 && test "$(grep -c -e LAKEDOJO_ERROR -e 'WithFallback(_)' "$evcxr")" = 3 \
 && cargo build --release --locked --manifest-path runner/Cargo.toml --target-dir /tmp/runner \
 && sh licences.sh "$CARGO_HOME/registry" licenses \
 && install -D /tmp/runner/release/lakedojo-rust bin/lakedojo-rust && rm -rf /tmp/runner runner
COPY --chmod=755 notebooks/rust/lakedojo lakedojo
COPY --chmod=755 notebooks/rust/evcxr.toml ./
COPY --chmod=755 notebooks/rust/crates.lock built/Cargo.lock
# The compiler must stay at this path, or everything would be compiled again.
RUN mv "$(rustc --print sysroot)" toolchain && ln -s toolchain/lib/rustlib/*-linux-gnu/lib std
ENV PATH=/opt/rust/toolchain/bin:/usr/bin:/bin CARGO_HOME=/opt/rust/cargo LD_LIBRARY_PATH=/opt/rust/std
RUN mkdir -p fetch/src && touch fetch/src/lib.rs && cp built/Cargo.lock fetch/ \
 && { printf '[package]\nname = "ctx"\nversion = "1.0.0"\nedition = "2024"\n'; \
      sed -n '/^\[dependencies\]/,$p' evcxr.toml; } > fetch/Cargo.toml \
 && cargo fetch --locked --manifest-path fetch/Cargo.toml \
 && sh licences.sh "$CARGO_HOME/registry" licenses && rm licences.sh \
 && mkdir -p licenses/rust && cp -r toolchain/share/doc/rust/. licenses/rust/ \
 && EVCXR_CONFIG_DIR=/opt/rust EVCXR_TMPDIR=/opt/rust/built bin/lakedojo-rust --build \
 && rm -rf fetch built/src built/.cargo \
 && find built/target -name ctx -prune -exec rm -rf {} + \
 && find built/target -name 'libcode_*' -delete

# Runs the Python and Rust of notebooks. Compose gives it no network and few rights.
FROM python:3.13-slim AS notebooks-python
WORKDIR /app
COPY notebooks/requirements.txt ./
# Some packages that people add, such as lightgbm, need this library from the system.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir -r requirements.txt
COPY --chmod=755 LICENSE NOTICE licences.py /licenses/
RUN python /licenses/licences.py
COPY --chmod=755 notebooks/server.py notebooks/lakedojo_notebook.py notebooks/unpack.py notebooks/web_door.py ./
CMD ["python", "server.py"]

FROM notebooks-python AS notebooks-rust
# Rust needs a linker.
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev && rm -rf /var/lib/apt/lists/*
COPY --from=rust /opt/rust /opt/rust
RUN python /licenses/licences.py

FROM notebooks-${NOTEBOOKS} AS notebooks

# Runs the apps that people make. Compose gives it no network and few rights, as for notebooks.
FROM notebooks-python AS apps
COPY notebooks/apps-requirements.txt ./
RUN pip install --no-cache-dir -r apps-requirements.txt && python /licenses/licences.py
# Plotly loads the shapes for its maps from the internet, which apps may not have. lakedojo_page.py has them.
RUN file=$(grep -rl "https://cdn.plot.ly/un/" "$(python -c 'import streamlit; print(streamlit.__path__[0])')/static") \
    && sed -i "s|https://cdn.plot.ly/un/|_lakedojo/maps/|" $file
COPY --chmod=755 notebooks/apps.py notebooks/keep.py ./
COPY --chmod=755 notebooks/in_app ./in_app
RUN python -m compileall -q in_app
CMD ["python", "apps.py"]

FROM python:3.13-slim AS app
WORKDIR /app
COPY server/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY server/install_extensions.py ./
ENV LAKEDOJO_DUCKDB_EXTENSIONS=/app/duckdb_extensions
RUN python install_extensions.py
COPY --chmod=755 server/lakedojo ./lakedojo
COPY --chmod=755 --from=web /web/dist ./web
COPY --chmod=755 LICENSE NOTICE licences.py /licenses/
RUN python /licenses/licences.py
RUN useradd --system --uid 10001 lakedojo && install -d -o lakedojo -m 700 /backups
USER lakedojo
EXPOSE 8080
CMD ["uvicorn", "lakedojo.main:app", "--host", "0.0.0.0", "--port", "8080"]
