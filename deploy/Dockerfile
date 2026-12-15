FROM python:3.12-slim
RUN pip install --no-cache-dir starlette==1.10.0 uvicorn==0.56.0
WORKDIR /app
COPY relay_server.py /app/
ENV RELAY_DB=/data/relay.db PYTHONUNBUFFERED=1
USER 10000:10000
EXPOSE 8766
CMD ["python", "relay_server.py", "serve", "--host", "0.0.0.0", "--port", "8766"]
