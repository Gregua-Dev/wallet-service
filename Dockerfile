FROM debian:bookworm-slim AS dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates git cmake g++ make libpq-dev libssl-dev uuid-dev zlib1g-dev
WORKDIR /build
RUN git clone --depth 1 --branch 1.9.6 https://github.com/open-source-parsers/jsoncpp.git && \
    cmake -S jsoncpp -B json-build -DCMAKE_INSTALL_LIBDIR=lib -DJSONCPP_WITH_TESTS=OFF -DJSONCPP_WITH_POST_BUILD_UNITTEST=OFF && \
    cmake --build json-build -j2 --target install && ldconfig
RUN git clone --depth 1 --branch 7.10.1 https://github.com/jtv/libpqxx.git && \
    cmake -S libpqxx -B pq-build -DBUILD_TEST=OFF -DBUILD_SHARED_LIBS=OFF -DCMAKE_CXX_STANDARD=20 && \
    cmake --build pq-build -j2 --target install
RUN git clone --depth 1 --branch v1.9.11 --recursive --shallow-submodules https://github.com/drogonframework/drogon.git && \
    cmake -S drogon -B drogon-build -DCMAKE_CXX_STANDARD=20 -DBUILD_TESTING=OFF \
      -DBUILD_CTL=OFF -DBUILD_EXAMPLES=OFF -DBUILD_ORM=OFF && \
    cmake --build drogon-build -j2 --target install
COPY CMakeLists.txt .
COPY src src
FROM dependencies AS sanitizers
RUN cmake -S . -B app -DCMAKE_BUILD_TYPE=Sanitizers && cmake --build app -j2
RUN apt-get update && apt-get install -y --no-install-recommends curl && ldconfig
RUN install -d -m 0700 -o 10001 -g 10001 /tmp/wallet-uploads
COPY public /srv/wallet
ENV ASAN_OPTIONS=halt_on_error=1:exitcode=86 \
    UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1:exitcode=87
USER 10001:10001
CMD ["/build/app/wallet-service"]

FROM dependencies AS build
RUN cmake -S . -B app -DCMAKE_BUILD_TYPE=Release && cmake --build app -j2

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl libpq5 libssl3 libuuid1 zlib1g libstdc++6 && rm -rf /var/lib/apt/lists/*
COPY --from=build /usr/local/lib/libjsoncpp.so* /usr/local/lib/
COPY --from=build /build/app/wallet-service /usr/local/bin/
RUN ldconfig && ldd /usr/local/bin/wallet-service > /tmp/libs && ! grep -q 'not found' /tmp/libs
RUN install -d -m 0700 -o 10001 -g 10001 /tmp/wallet-uploads
COPY public /srv/wallet
USER 10001:10001
EXPOSE 8080
CMD ["/usr/local/bin/wallet-service"]
