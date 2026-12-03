# Dockerfile para o FlexRIC (ASGARD / E2AP_V1 + KPM_V2_03)
FROM debian:bookworm-slim AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential cmake git libssl-dev libpcre3-dev libsctp-dev \
    libsqlite3-dev swig python3-dev pkg-config && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /flexric
COPY flexric/ .

# Build do FlexRIC com contrato E2AP_V1 + KPM_V2_03 (compatível com ns-3.42)
RUN mkdir -p build && cd build && \
    cmake .. \
      -DCMAKE_BUILD_TYPE=Release \
      -DE2AP_VERSION=E2AP_V1 \
      -DKPM_VERSION=KPM_V2_03 \
      -DXAPP_DB=NONE_XAPP && \
    make -j"$(nproc)"

# Runtime
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    libssl3 libsctp1 libsqlite3-0 && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /flexric
COPY --from=builder /flexric/build/ /flexric/build/
COPY flexric/flexric.conf /flexric/flexric.conf

ENV LD_LIBRARY_PATH=/flexric/build/src/ric:/flexric/build/src/xApp:/flexric/build/src/sm/rc_sm:/flexric/build/src/sm/kpm_sm/kpm_sm_v02.03:/flexric/build/src/sm/mac_sm:/flexric/build/src/sm/rlc_sm:/flexric/build/src/sm/pdcp_sm:/flexric/build/src/sm/slice_sm:/flexric/build/src/sm/gtp_sm:/flexric/build/src/sm/tc_sm

ENTRYPOINT ["/flexric/build/examples/xApp/c/xapp_energy_saver"]
