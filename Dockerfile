FROM python:3.13-slim

WORKDIR /action

COPY main.py /action/main.py

ENTRYPOINT ["python", "/action/main.py"]
