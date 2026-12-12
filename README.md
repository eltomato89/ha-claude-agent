# Claude Agent für Home Assistant

Eine HACS-Integration, mit der Claude als Agent in deinem Smarthome arbeitet:

- **Aufgaben (Tasks)** mit eigenem Prompt, verwaltet in der HA-Oberfläche. Automationen, ein Button oder der Agent selbst starten sie.
- Der Agent liest dein Haus über **ha-mcp** (States, Attribute, History, Templates) und über ein eingebautes Abfrage-Tool, z.B. `tibber.get_prices`, `weather.get_forecasts` und Solcast.
- Er **plant Aktionen für feste Uhrzeiten**: Akkumodus-Fenster, Service-Aufrufe und Folge-Runs. Ausgeführt werden sie später ohne Claude, deterministisch und auch nach einem Neustart.
- Der **Hausakku läuft ausschließlich über EVCC**, über dessen externen Batteriemodus. So kommen sich EVCC und der Agent nicht in die Quere.
- **Push-Benachrichtigungen** an die Companion-App.
- **Assist-Chat** über eigene Konversations-Agenten.

## Wie der Akku mit EVCC zusammenspielt

```
Agent-Plan / Automation / Dashboard / du
                │
     select.claude_agent_akkumodus   (auto | normal | hold | charge)
                │   Integration sendet alle 30 s
                ▼
     EVCC  POST /api/batterymode/<mode>      ← EVCC schreibt in den Wechselrichter
           DELETE /api/batterymode  (auto)   ← EVCC entscheidet wieder selbst
```

- **`auto`**: Die Integration hält sich raus. EVCC macht alles selbst, auch die Entladesperre beim Schnellladen.
- **`hold` / `charge` / `normal`**: Die Integration setzt EVCCs externen Modus. EVCC verwirft ihn nach 60 s, deshalb sendet die Integration ihn alle 30 s neu. `hold` (Entladesperre) wird an EVCC als `holddischarge` gesendet; so heißt der Modus seit EVCC 0.320.
- **Fällt HA aus**, geht EVCC nach spätestens 60 s von selbst auf normal zurück.
- **Eine manuelle Änderung** des Selects während eines geplanten Fensters gewinnt: Das Fenster endet, und du bekommst eine Benachrichtigung.
- **Kill-Switch:** `switch.claude_agent_agent_darf_handeln` aus bedeutet: Geplante Aktionen werden übersprungen, der Akku geht zurück an EVCC und der Agent darf nichts mehr planen.

**Empfehlungen für EVCC:**
- Den Netzlade-Preis aus EVCC (`batteryGridChargeLimit`) deaktivieren, wenn der Agent das Netzladen plant. Sonst gibt es zwei Planer.
- Die Wechselrichter- und Akku-Entities in HA unter **Gesperrte Entitäten** eintragen. Der Agent darf sie dann weder direkt noch geplant ändern.

## Voraussetzungen

1. **Home Assistant 2026.11 oder neuer.** Ab dieser Version nutzt Home Assistant `httpx2`, das das Anthropic-SDK ab Version 2 voraussetzt.
2. Einen **Anthropic API-Key** von console.anthropic.com. Abgerechnet wird pro Token. Ein Claude-Abo funktioniert hier nicht.
3. Das **ha-mcp** Add-on (github.com/homeassistant-ai/ha-mcp). Die URL steht im Add-on-Log, z.B. `http://homeassistant.local:9583/private_xxxx`. Behandle sie wie ein Passwort.
4. **EVCC** muss im Netz erreichbar sein, z.B. `http://evcc.local:7070`. Ohne EVCC-URL wird der Akkumodus nur simuliert, gut zum Testen.

## Installation

1. HACS → Benutzerdefinierte Repositories → dieses Repository hinzufügen (Typ *Integration*).
2. **Claude Agent** installieren und HA neu starten.
3. Einstellungen → Geräte & Dienste → **Claude Agent** hinzufügen.
4. API-Key eingeben. Dann ha-mcp-URL, EVCC-URL, Modell, Benachrichtigungsziele (`mobile_app_…`) und die gesperrten Entitäten setzen.
5. Unter der Integration **Aufgabe hinzufügen** wählen. Für den Chat zusätzlich **Assist-Agent hinzufügen**; er erscheint dann unter Sprachassistenten als Konversations-Agent.

## Aufgaben (Tasks)

| Feld | Bedeutung |
|---|---|
| Aufgabe / Prompt | Was der Agent tun soll, in deinen Worten |
| Berechtigungen | `read`: lesen, inkl. Abfrage-Dienste<br>`write`: Services direkt aufrufen<br>`schedule`: Aktionen planen<br>`battery`: Akkufenster planen<br>`notify`: benachrichtigen |
| Kontext-Entitäten | Zustand und Attribute gehen bei jedem Run direkt mit, das spart Tool-Aufrufe |
| Modell / Effort | Überschreibt die Standardwerte. Für Akku-Planung reicht meist `medium` |
| Testmodus | Plant nur, führt nichts aus und sendet nichts |
| Neue Runs ersetzen offene Planung | Jeder Run plant den kompletten Zeitraum neu, seine alten offenen Pläne werden verworfen. Schlägt der Run fehl, bleibt der alte Plan bestehen |
| Tools erlauben/sperren | Glob-Muster für ha-mcp-Tools. Standardmäßig gesperrt sind Konfigurations-, Lösch-, Neustart- und Backup-Tools |

### Beispiel: Akku-Planung

Prompt:

```text
Plane einmal täglich, wann der Hausakku aus dem Netz geladen oder gesperrt werden soll.
Daten:
- Strompreise heute+morgen mit query_data tibber.get_prices (start: jetzt, end: morgen 23:59)
- PV-Prognose: sensor.solcast_pv_forecast_prognose_heute / _morgen (Attribut detailedForecast)
- Wetter: weather.forecast_home (query_data weather.get_forecasts, type hourly)
- Akku: sensor.akku_soc (Kapazität 10 kWh, max. Ladeleistung 5 kW, Wirkungsgrad ~90 %)
- Hausverbrauch: im Schnitt 0,4 kW nachts, 0,6 kW tagsüber, Abendspitze 17–21 Uhr.
Ziel: möglichst günstig durch Abend und Nacht kommen.
- Aus dem Netz laden ('charge') nur, wenn der Preisunterschied zur teuren Zeit die Verluste
  klar übersteigt (> 8 ct/kWh) und die PV den Akku bis zur Abendspitze nicht ohnehin füllt.
- In günstigen Stunden kann 'hold' sinnvoll sein, damit der Akku für teure Stunden voll bleibt.
- Sonst nichts planen (EVCC regelt den Akku).
Schick mir eine kurze Push-Nachricht mit dem Plan, aber nur wenn du etwas planst.
```

Kontext-Entitäten: `sensor.akku_soc`, `sensor.solcast_pv_forecast_prognose_heute`, `sensor.solcast_pv_forecast_prognose_morgen`, `sensor.electricity_price_zuhause`
Berechtigungen: `read`, `battery`, `schedule`, `notify`

Automation (Tibber veröffentlicht die Preise für morgen gegen 13 Uhr):

```yaml
automation:
  - alias: "Claude: Akku-Planung"
    triggers:
      - trigger: time
        at: "14:00:00"
    actions:
      - action: claude_agent.run_task
        data:
          task: Akku-Planung
        response_variable: plan
      - action: logbook.log
        data:
          name: Claude Akku-Planung
          message: "{{ plan.summary }}"
```

### Beispiel: Hinweise

```text
Prüfe, ob mir etwas auffallen sollte: Fenster offen, während es in den nächsten 2 Stunden
regnet oder draußen < 5 °C ist; Waschmaschine fertig, aber Tür nicht geöffnet;
ungewöhnlich hoher Verbrauch. Nur bei echten Auffälligkeiten eine kurze Push-Nachricht.
```

Berechtigungen `read` und `notify`, Modell z.B. `claude-haiku-5-5`, Effort `low`, gestartet stündlich per Automation.

## Entitäten

| Entität | Inhalt |
|---|---|
| `select.claude_agent_akkumodus` | auto / normal / hold / charge. Der einzige Ort, an dem in HA der Akkumodus gesetzt wird |
| `switch.claude_agent_agent_darf_handeln` | Kill-Switch |
| `calendar.claude_agent_planung` | Alle geplanten und vergangenen Aktionen mit Begründung, dazu jeder Run mit seiner Entscheidung |
| `sensor.claude_agent_nachste_aktion` | Zeitpunkt der nächsten Aktion |
| `sensor.claude_agent_offene_planung` | Anzahl offener Aktionen, Details in den Attributen |
| `sensor.<task>_letzte_entscheidung` | Entscheidung des letzten Runs als Klartext. In den Attributen: vollständige Zusammenfassung, Plan, Benachrichtigungen, Kosten |
| `sensor.claude_agent_letzte_aktivitat` | Zeitpunkt des letzten Runs. Im Attribut `runs` stehen die letzten 15 Runs mit ihren Entscheidungen |
| `button.<task>_jetzt_ausfuhren` | Startet den Run sofort |

Die genauen Entity-IDs hängen von deiner HA-Sprache ab.

## Nachvollziehen, was der Agent getan hat

- **Logbuch / Aktivität:** Jeder Run schreibt seine Entscheidung ins HA-Logbuch, z.B. „Batterie aus Netz laden: Kein Netzladen: Ersparnis nur ca. 0,12 € (< 0,30 €)“. Ebenso jede ausgeführte, übersprungene, übersteuerte oder fehlgeschlagene Aktion. Zu sehen unter **Logbuch** oder im Aktivitäts-Tab der Entität.
- **Kalender „Planung“:** Zeigt geplante Aktionen und jeden vergangenen Run mit seiner Entscheidung. Ein Klick auf den Termin öffnet die vollständige Begründung.
- **Verlauf über Neustarts:** Die letzten 100 Runs werden gespeichert und überstehen einen Neustart von HA.

Dashboard-Karte (Markdown) mit den letzten Entscheidungen:

```yaml
type: markdown
title: Claude Agent
content: >
  {% for r in state_attr('sensor.claude_agent_letzte_aktivitat', 'runs') or [] %}
  **{{ as_timestamp(r.time) | timestamp_custom('%d.%m. %H:%M') }}** · {{ r.task }}{{ ' (Test)' if r.dry_run }}

  {{ r.decision }}{% if r.planned %} → {{ r.planned | join(', ') }}{% endif %}

  {% endfor %}
```

## Dienste

- **`claude_agent.run_task`**: Parameter `task`, `extra_context`, `dry_run`. Liefert die Zusammenfassung und den Plan als Response zurück.
- **`claude_agent.cancel_scheduled`**: Parameter `id`, `task` oder `all`.
- **`claude_agent.clear_battery_override`**: gibt den Akku sofort an EVCC zurück.

Events: `claude_agent_run_finished`, `claude_agent_action_executed`, `claude_agent_action_failed`.

## Sicherheit und Kosten

- Planungen gehen nur bis 48 h im Voraus, höchstens 50 offene Aktionen. Zeiten werden geprüft, überlappende Akkufenster eines Runs werden abgelehnt.
- Verpasste Aktionen verfallen nach 10 min, z.B. wenn HA gerade aus war, und du bekommst eine Benachrichtigung. Laufende Akkufenster werden nach einem Neustart fortgesetzt.
- Aktionen auf gesperrte Entitäten und auf den Akkumodus-Select werden abgelehnt, sowohl über `schedule_action` als auch über ha-mcp. `homeassistant.stop`/`restart` sind gesperrt.
- Die Kosten stehen pro Run im Sensor `letzter Run` (`cost_usd`). System-Prompt und Tools werden gecacht.
- Lehnt Claude Opus 5.5 oder Sonnet 5.5 eine Anfrage ab, springt per Standard automatisch ein anderes Modell ein (server-seitiger Fallback). Du kannst das in den Einstellungen abschalten.

## Entwicklung

```bash
pip install pytest-homeassistant-custom-component anthropic mcp hassil home-assistant-intents gazetteer-matcher
pytest
```

Hinweis: Solange `pytest-homeassistant-custom-component` noch auf Home Assistant 2026.10 (vor `httpx2`) steht, laufen die Tests nur mit `anthropic<1`. Die Integration selbst braucht auf Home Assistant 2026.11+ `anthropic>=2.3.0`.
