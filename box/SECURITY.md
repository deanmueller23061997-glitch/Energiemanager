# Sicherheitsrichtlinie Energiemanager-Box

> **ENTWURF** – vor dem Verkauf prüfen und ergänzen. Kein Rechtsrat; die Einordnung in den Cyber Resilience Act
> (CRA, Verordnung (EU) 2024/2847) und die konkreten Pflichten bitte fachkundig prüfen lassen.

## Schwachstelle melden

Bitte Sicherheitslücken **nicht** öffentlich (z. B. als Issue) melden, sondern vertraulich an:

**`sicherheit@BEISPIEL.INVALID`** ← **PLATZHALTER, vor Veröffentlichung durch echte Adresse ersetzen**

Hilfreich sind: betroffene Version (`GET /api/update` oder Datei `energiemanager_box/__init__.py`), Beschreibung,
Schritte zum Nachstellen, mögliche Auswirkung. Wer meldet, wird auf Wunsch in den Versionshinweisen genannt.
Wir gehen gegen gutgläubige Meldende nicht rechtlich vor.

## Unsere Reaktionszeiten

| Schritt | Frist |
|---|---|
| Eingangsbestätigung an Meldende | innerhalb von 3 Werktagen |
| Erste Bewertung (Schweregrad, betroffene Versionen) | innerhalb von 10 Werktagen |
| Behebung kritischer/hoher Lücken | so schnell wie möglich, Ziel 30 Tage |
| Veröffentlichung eines Hinweises | mit dem Update, das die Lücke schließt |

**Aktiv ausgenutzte Schwachstellen und schwerwiegende Vorfälle** meldet der Hersteller nach dem CRA über die
Single Reporting Platform der EU (an das zuständige CSIRT und die ENISA):

- Frühwarnung innerhalb von **24 Stunden** nach Kenntnis,
- Meldung innerhalb von **72 Stunden**,
- Abschlussbericht spätestens **14 Tage** nach Verfügbarkeit einer Korrektur (Schwachstelle) bzw. innerhalb
  **eines Monats** nach der 72-Stunden-Meldung (Vorfall).

Diese Meldepflichten gelten seit dem **11.09.2026**; die übrigen Pflichten des CRA (u. a. Anforderungen an die
Produkte selbst) gelten ab dem **11.12.2027**.
Quellen (abgerufen 11.12.2026): EU-Kommission, „CRA reporting“ –
https://digital-strategy.ec.europa.eu/en/policies/cra-reporting ; NCSC Irland, „EU Cyber Resilience Act“ –
https://ncsc.gov.ie/cra/ ; Verordnung (EU) 2024/2847, Art. 14 und Art. 71.

## Updates

- Sicherheitsupdates werden kostenlos bereitgestellt, und zwar mindestens für den **Unterstützungszeitraum**
  von **[PLATZHALTER: z. B. 5 Jahren] ab Verkauf** (der CRA verlangt in der Regel mindestens 5 Jahre, sofern das
  Produkt nicht erwartbar kürzer genutzt wird).
- Updates sind mit dem Release-Schlüssel des Herstellers (Ed25519) signiert. Die Box installiert nur Pakete mit
  gültiger Signatur und passender SHA-256-Prüfsumme und nie eine ältere Version als die laufende.
- Sicherheitsupdates werden getrennt von Funktionsupdates angeboten, wo das technisch möglich ist.
- Eine Software-Stückliste (SBOM, CycloneDX) liegt jedem Release bei: `sbom.cdx.json`.

## Unterstützte Versionen

| Version | Sicherheitsupdates |
|---|---|
| 3.x | ja |
| < 3.0 (Home-Assistant-Integration 2.x) | nein – bitte auf 3.x wechseln |

## Sicherheitsfunktionen der Box (Kurzfassung)

Einrichtungscode für das erste Passwort, Passwort als scrypt-Hash, Sitzungs-Cookie `HttpOnly`/`SameSite=Strict`,
Sperre nach 10 Fehlversuchen je IP für 15 Minuten, Dienst ohne Root-Rechte, signierte Updates mit Rollback
(in der Web-App angezeigt, Installation nur nach Bestätigung), MQTT zu Home Assistant wahlweise mit TLS und
stets geprüftem Broker-Zertifikat (Kette und Hostname, optional eigene CA; ohne TLS im Klartext).
Die Box ist für das Heimnetz gedacht und soll **nicht** direkt aus dem Internet erreichbar sein (kein HTTPS,
keine Portfreigabe im Router).
