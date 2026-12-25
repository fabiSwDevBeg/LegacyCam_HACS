# syntax=docker/dockerfile:1
FROM python:3.12-slim
RUN python -m pip install --no-cache-dir --only-binary=:all: opencv-python-headless==4.13.0.92
WORKDIR /app
ADD --chmod=0444 --checksum=sha256:c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063 https://huggingface.co/opencv/object_detection_yolox/resolve/main/object_detection_yolox_2022nov.onnx /app/yolox.onnx
ADD --chmod=0444 --checksum=sha256:8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4 https://huggingface.co/opencv/face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx /app/yunet.onnx
COPY server.py .
LABEL org.opencontainers.image.version="1.2.0"
USER 65534:65534
EXPOSE 8091
CMD ["python", "-u", "server.py"]
