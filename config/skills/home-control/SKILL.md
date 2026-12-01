---
name: home-control
domain: nova
description: 'Control the user''s smart home through Home Assistant: lights, switches, climate, covers and blinds, media players, scenes, vacuums, and (with explicit confirmation) locks and alarms. Uses NOVA''s home_* MCP tools (server `nova`), which enforce safety rules and log every action on NOVA''s Home page.'
when_to_use: turn on or off the lights, dim a light, set the heating, close the blinds, start the vacuum, what is the temperature, is the door locked, play or pause music, run a scene, good night routine, home status
---

# home-control

Needs the Home module (`nova module add home`) and a connected Home Assistant. You control devices **only** through NOVA's MCP tools (server `nova`):

| Tool | Use |
|---|---|
| `home_list_devices` | Find devices (filter by `area` = room, or `domain`). Always call it before acting, then use exact `entity_id`s. |
| `home_get_state` | Full state and attributes of one entity (brightness, setpoint, media title ...). |
| `home_control` | Call one service on one entity. |

Never call the Home Assistant API directly, never use its token with `curl`, and never ask the user for it.

## How to act
1. **Resolve the entities.** "The bedroom light" means `home_list_devices` with `area: "<room>"` and `domain: "light"`. If several match or the request is ambiguous, ask which one (act on all only when the user said "all").
2. **Check the current state first** when it matters ("already off": say so, do nothing).
3. **Act, one entity per call.** Common calls:
   - lights: `turn_on` with `{brightness_pct: 0-100}`, `{color_temp_kelvin}` or `{rgb_color: [r,g,b]}`; `turn_off`; `toggle`
   - switch, fan, input_boolean: `turn_on`, `turn_off`; fan `set_percentage {percentage}`
   - climate: `set_temperature {temperature}`, `set_hvac_mode {hvac_mode: heat|cool|off|auto}`
   - cover: `open_cover`, `close_cover`, `set_cover_position {position}`
   - media_player: `media_play_pause`, `volume_set {volume_level: 0-1}`, `turn_off` (NOVA accepts any Home Assistant service on its controllable domains except `reload`, `remove`, `delete`, `set_code`, `clear_code`)
   - scene and script: `turn_on`; vacuum: `start`, `return_to_base`
4. **Report briefly** what changed (entity and new state). If a call fails, say it failed and why; do not retry blindly.

## Safety rules
- **Security-sensitive devices** (locks, alarm panels, sirens, garage, door and gate covers) need explicit confirmation. Ask the user ("Unlock the door now?"), wait for a clear yes, then call `home_control` with `confirm: true`. Never set `confirm: true` on your own judgement, from a schedule, or because an earlier message in a different task said yes.
- Never disarm an alarm or unlock a door as part of a multi-step "routine" unless that specific step was confirmed in the conversation.
- Read-only things (sensors, weather, presence) can be reported freely.
- If Home Assistant is not connected, tell the user to open NOVA's **Home** page and connect it. Do not try to work around it.

## Diagnose: is the integration healthy (for example after a reboot)?
When the user says the link between NOVA and Home Assistant "isn't working", diagnose **read-only**. This is the one place `curl` against NOVA's Home API is allowed (NOVA's own token, never Home Assistant's):

```bash
T=$(cat ~/.local/share/nova/secret)
curl -s -H "X-Nova-Token: $T" http://127.0.0.1:4700/api/home/status
curl -s -H "X-Nova-Token: $T" http://127.0.0.1:4700/api/home/entities
curl -s -H "X-Nova-Token: $T" "http://127.0.0.1:4700/api/home/actions?limit=10"
```

- `status` answers `{"configured": true, "connected": true, ...}`; that is the verdict for the link. `actions` lists recent page and agent calls with `ok` set (proof that control works).
- The Home routes are `status`, `config`, `entities`, `action`, `actions`, `tuya` and the camera routes. An unknown path does not answer JSON: check that the answer is JSON before trusting it.
- **Unavailable entities are usually a Home Assistant side problem, not the NOVA link.** Look at Home Assistant's own logs (wherever it runs) before blaming NOVA, and report what you find; do not try to fix Home Assistant unless asked.
- Right after a reboot Home Assistant may still be starting: re-check after a minute before declaring anything broken.
