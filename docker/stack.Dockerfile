# sidlifter/stackimage.sh overlays a local evidence checkout on the dependency image.
ARG DEPS
FROM ${DEPS} AS build
WORKDIR /evidence
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY deity_informant_evidence deity_informant_evidence
RUN pip wheel --no-deps --wheel-dir /wheels .

FROM ${DEPS}
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir --no-deps --force-reinstall /wheels/*.whl \
    && python -c "from deity_informant_evidence import native; native.mpu_of()"
