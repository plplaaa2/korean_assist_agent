# Repository tree

- README.md, CHANGELOG.md, AGENTS.md, tree.md, changelog.jsonl, caution.jsonl, .gitignore — repository documentation and settings.
- hacs.json — HACS repository metadata.
- custom_components/korean_assist_agent/ — Integration metadata (manifest.json), lifecycle (__init__.py), UI setup (config_flow.py), and Assist agent (conversation.py).
- custom_components/korean_assist_agent/{settings,correction}.py — Persisted correction options and candidate ranking.
- custom_components/korean_assist_agent/fallback.py — Fallback agent eligibility.
- custom_components/korean_assist_agent/{alarm,local_tools}.py — Local alarm routing and registered tool invocation.
- custom_components/korean_assist_agent/sentences/ko/alarm/ — Korean HA sentence templates for one-time and weekday/weekend setup, listing, cancellation, and silencing.
- custom_components/korean_assist_agent/climate.py and sentences/ko/climate/ — Local HVAC mode control and capability queries.
- custom_components/korean_assist_agent/scheduled_control.py and sentences/ko/scheduled_control/ — Local one-time power and cover scheduling, queries, rescheduling, and cancellation.
- custom_components/korean_assist_agent/brand/icon.png — Local integration icon for Home Assistant.
- tests/test_correction.py — regression checks for correction candidates and Home Assistant preview validation.
