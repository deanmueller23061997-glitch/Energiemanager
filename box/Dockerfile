FROM python:3.13-slim
RUN useradd --system --home /daten energie && mkdir /daten && chown energie /daten
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY energiemanager_box ./energiemanager_box
USER energie
VOLUME /daten
EXPOSE 8080 8887
# network_mode: host empfohlen, damit die Gerätesuche das Heimnetz sieht
CMD ["python", "-m", "energiemanager_box", "--port", "8080", "--daten", "/daten"]
