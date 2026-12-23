FROM python:3.12-slim
RUN python -m pip install --no-cache-dir --only-binary=:all: opencv-python-headless==4.13.0.92
WORKDIR /app
COPY server.py .
USER 65534:65534
EXPOSE 8091
CMD ["python", "-u", "server.py"]
