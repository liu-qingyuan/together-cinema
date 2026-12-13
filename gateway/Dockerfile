# Entry service image: one static binary, nothing else. CI builds it per architecture on a native
# runner and pushes it to GHCR; the pages it serves come from the checkout's web/ (compose.gateway.yml).
FROM rust:1.97-alpine AS build
RUN apk add --no-cache musl-dev
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY src ./src
RUN cargo build --release --locked && cp target/release/gateway /gateway

FROM scratch
COPY --from=build /gateway /gateway
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["/gateway"]
