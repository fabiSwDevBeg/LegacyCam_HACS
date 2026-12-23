# syntax=docker/dockerfile:1
FROM python:3.12-slim
RUN python -m pip install --no-cache-dir --only-binary=:all: opencv-python-headless==4.13.0.92
WORKDIR /app
ADD --chmod=0444 --checksum=sha256:c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063 https://huggingface.co/opencv/object_detection_yolox/resolve/main/object_detection_yolox_2022nov.onnx /app/yolox.onnx
COPY server.py .
LABEL org.opencontainers.image.version="1.1.0"
USER 65534:65534
EXPOSE 8091
CMD ["python", "-u", "server.py"]
