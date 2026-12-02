# dictate-register: a static Go binary in an empty image (no base image to
# pull, nothing else inside). Build the binary first, outside Docker:
#   cd dictatenet && CGO_ENABLED=0 GOOS=linux GOARCH=amd64 \
#     go build -trimpath -ldflags="-s -w" -o ../server-eu/register/dictate-register ./cmd/dictate-register
FROM scratch
COPY dictate-register /dictate-register
COPY --chown=65532:65532 data/ /data/
USER 65532:65532
EXPOSE 8090
ENTRYPOINT ["/dictate-register"]
