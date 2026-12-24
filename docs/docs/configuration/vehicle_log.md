---
id: vehicle_log
title: Vehicle Log
---

The vehicle log lists every vehicle your chosen cameras saw, with the time, camera, photo, license plate, color, make, model, body type, and whether it was towing a trailer. Vehicles with a plate you know, such as those of family and workers, are shown by name. All others are marked **Unfamiliar**.

Open it from **Vehicles** in the menu. You can search and filter it, download it as a spreadsheet, and open the footage of each vehicle.

## How it works

| Detail                                    | Where it comes from                                                                                      |
| ----------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| Plate                                     | [License plate recognition](/configuration/license_plate_recognition), which runs on the Frigate machine |
| Known or unfamiliar                       | The plate, compared with `known_plates`                                                                  |
| Color, make, model, body type and trailer | One photo per vehicle, sent to your [Generative AI provider](/configuration/genai/genai_config)          |

The AI is asked once, after the vehicle has left or stopped being tracked. It is never asked about each video frame.

:::warning

Treat the color, make, and model as a lead, not as proof. They are an AI's reading of one photo and can be wrong. Entries with a low confidence are marked as a guess. Check the photo and footage before you act on an entry or hand it to the police.

:::

## Configuration

```yaml
vehicle_recognition:
  enabled: True

objects:
  track:
    - person
    - car
    - motorcycle

lpr:
  enabled: True
  known_plates:
    Farm truck:
      - "ABC123"
    Sam (worker):
      - "XYZ789"

snapshots:
  enabled: True
  retain:
    default: 10
    objects:
      car: 90
      motorcycle: 90

genai:
  vehicles:
    provider: ollama
    base_url: http://192.168.1.50:11434
    model: qwen3-vl:4b
```

Restart Frigate after you change these settings. Snapshots must be enabled, because the photo is what the AI looks at and what keeps the entry in the log.

### Choosing where the AI runs

The color, make, and model need a vision model, which is far heavier than the rest of Frigate. A small computer with 4 GB of memory can't run one alongside Frigate. You can:

- Run the model on another computer on your network, such as a desktop with a graphics card, using [Ollama or llama.cpp](/configuration/genai/genai_config). Photos stay on your network.
- Use a cloud provider. This needs internet, usually costs money, and sends a photo of each vehicle to that company.
- Turn it off. The log still records the time, photo, and plate:

```yaml
vehicle_recognition:
  enabled: True
  ai_details: False
```

If the AI can't be reached when a vehicle passes, that entry is kept without a color, make, or model. It is not tried again later.

License plate recognition has its own [minimum requirements](/configuration/license_plate_recognition#minimum-system-requirements), including a processor with AVX2, which many older laptops don't have.

### Leaving out a public road

Turn the log off for a camera that faces a road, or draw a [zone](/configuration/zones) on your own land and only log vehicles that enter it:

```yaml
cameras:
  main_gate:
    zones:
      driveway:
        coordinates: 0.1,0.9,0.9,0.9,0.7,0.4,0.3,0.4
    vehicle_recognition:
      required_zones:
        - driveway
  road_view:
    vehicle_recognition:
      enabled: False
    lpr:
      enabled: False
```

`required_zones` controls the log and what is sent to the AI. Plates are still read across the whole picture, so aim the camera away from the road or turn `lpr` off where you can.

## At night

- **Color** is not visible in infrared night vision. Frigate detects infrared photos and leaves the color empty instead of recording a guess. A white light at the gate gives you color at night.
- **Plates** depend mostly on the camera. Plates reflect infrared light, so a normal night setting often turns them into a white blur. Use a camera aimed at one narrow spot where vehicles slow down, with its own infrared light, a fast fixed shutter, and lowered exposure. See [dedicated LPR cameras](/configuration/license_plate_recognition#dedicated-lpr-cameras).
- A camera set up like that shows little besides the plate. Pair it with a second camera that sees the whole vehicle. Each camera makes its own entry, so match the two by time.

## How long entries are kept

An entry is deleted once both its snapshot and its recording have expired. Set the number of days with `snapshots.retain`, as in the example above.

To keep an entry that is part of an incident, an admin can select the star next to it. This keeps the entry and photo until the star is removed. It does not keep the video, so [export](/configuration/record) any footage you need.

## Times

The log shows when Frigate saw the vehicle. If a camera's video reaches Frigate late, for example when saved clips are played back to it, the time in the log is late too. Use the time printed on the picture in that case.
