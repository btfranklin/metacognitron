FROM node:26-bookworm@sha256:b355f0cc26c413eda7a4e04be3d14a992b5aa37ee2a5d772f626f01f77c47255
RUN apt-get update && apt-get install -y --no-install-recommends python3 ripgrep git bash \
    && rm -rf /var/lib/apt/lists/* && npm install -g typescript@6.0.3
COPY bridge.py /opt/bridge.py
WORKDIR /workspace
USER node
ENTRYPOINT ["python3","-IB","/opt/bridge.py"]
