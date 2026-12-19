# tools/stackimage.sh: an awhbitahl checkout (the context) installed over the dependency image DEPS.
ARG DEPS
FROM rust:1.100-slim-trixie AS rust

FROM ${DEPS} AS build
ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo PATH=/usr/local/cargo/bin:$PATH
ARG JOBS=8
COPY --from=rust /usr/local/rustup /usr/local/rustup
COPY --from=rust /usr/local/cargo /usr/local/cargo
RUN pip install --no-cache-dir maturin
WORKDIR /awhbitahl
COPY Cargo.toml Cargo.lock pyproject.toml README.md LICENSE ./
COPY crates crates
COPY awhbitahl awhbitahl
RUN CARGO_BUILD_JOBS=${JOBS} maturin build --release --locked -i python -o /wheels

FROM ${DEPS}
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir --no-deps --force-reinstall /wheels/*.whl \
    && python -c "from awhbitahl import native; native.mpu_of()" \
    && pip list | grep -i "awhbitahl\|jennings\|vagrant\|deity\|darc\|pysidtracker\|levytayshun"
