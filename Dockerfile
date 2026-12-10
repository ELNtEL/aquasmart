FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY agent.py simulator.py agent.manifest.json ./
COPY dashboard ./dashboard
EXPOSE 5000
CMD ["python", "agent.py"]
