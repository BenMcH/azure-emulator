FROM scratch
LABEL org.opencontainers.image.source="https://github.com/BenMcH/azure-emulator"
COPY --chown=65532:65532 root/ /
ENV PATH=/bin LD_LIBRARY_PATH=/usr/lib:/lib:/lib64 EMULATOR_DEFAULT_HOST=0.0.0.0
WORKDIR /app
USER 65532:65532
EXPOSE 5672 8081 8443 10000 10001 10002 10003 18082
ENTRYPOINT ["/app/azure-emulator"]
