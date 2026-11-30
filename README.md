# SmartCrop — Distributed Precision Agriculture System

[![Live Demo](https://img.shields.io/badge/Live%20Demo-Vercel-10b981?style=for-the-badge&logo=vercel)](https://smartcrop-distributed-system.vercel.app/)
[![AI Microservice](https://img.shields.io/badge/AI%20Service-SnapDeploy-2563eb?style=for-the-badge)](https://smartcrop-ai-2290e.containers.snapdeploy.app/health)
[![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.12-3776ab?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![Django](https://img.shields.io/badge/Django-5.x-092e20?style=for-the-badge&logo=django&logoColor=white)](https://www.djangoproject.com/)
[![PyTorch](https://img.shields.io/badge/PyTorch-ResNet--18-ee4c2c?style=for-the-badge&logo=pytorch&logoColor=white)](https://pytorch.org/)

## Project Overview

**SmartCrop** is an intelligent precision agriculture platform built on a distributed, cloud-native architecture that combines **Artificial Intelligence (Computer Vision)**, **Internet of Things (IoT)**, **Edge Computing**, and **Cloud Computing**.

It enables farmers and agronomists to:
1. Upload crop leaf images for automated **plant disease classification** across **38 plant/disease classes** with tailored treatment recommendations.
2. Monitor real-time environmental telemetry (**air temperature**, **air humidity**, and **soil moisture**) from an **ESP32** IoT node.
3. Automate local irrigation (**water pump** and **servo valve**) directly at the edge while receiving **7-day irrigation forecasts** in the web hub.

---

## Live Demo

- **Production Web Application (Vercel):** [https://smartcrop-distributed-system.vercel.app/](https://smartcrop-distributed-system.vercel.app/)
- **AI Microservice Health Endpoint (SnapDeploy):** [https://smartcrop-ai-2290e.containers.snapdeploy.app/health](https://smartcrop-ai-2290e.containers.snapdeploy.app/health)
- **GitHub Repository:** [https://github.com/aimane-acn/smartcrop-distributed-system](https://github.com/aimane-acn/smartcrop-distributed-system)

---

## Key Features

- **Plant Disease Detection:** Upload leaf images and receive disease predictions, confidence scores, disease categories, and treatment guidance.
- **AI-Powered Image Classification:** Deep learning inference powered by a PyTorch **ResNet-18** model trained on **38 crop and disease classes**.
- **Smart Irrigation Recommendations:** Instant 7-day water need estimation (`Liters`) displayed in the Optimization & IoT Hub using a fast local heuristic (`Edge Mode`) by default, with optional remote AI inference.
- **Real-Time IoT Monitoring:** Live telemetry dashboard polling PostgreSQL-backed sensor records and persistent device heartbeats (`DeviceHeartbeat`).
- **Automatic Irrigation Control:** Autonomous edge control on the ESP32 that activates the water pump and opens the servo valve whenever soil moisture drops below **30%**.
- **Automatic Demo Mode & Live Data Switching:** Automatically switches between **Live IoT Mode** (when an active heartbeat is received within `IOT_DATA_STALE_TIMEOUT`, default `30s`) and **Demo Mode** (displaying simulated baseline values when the device is offline).
- **User Authentication & Profile Management:** Sign up, login, POST-only logout, and profile editing with persistent avatar storage.
- **Personal Analysis History:** Paginated per-user diagnostic history with isolated, user-scoped visual numbering (`ID: #1`, `#2`, ...) and individual/bulk deletion.
- **Persistent Cloud Storage:** Neon PostgreSQL for relational data/heartbeats and Cloudinary for profile avatars and uploaded leaf analysis images.
- **Automatic AI Microservice Cold-Start Management:** Non-blocking frontend status polling (`/api/ai/status/`) paired with automatic SnapDeploy container wake-up (`/api/ai/wake/`).

---

## System Architecture

SmartCrop uses **HTTPS REST** in production (between the Vercel serverless Django Gateway and the SnapDeploy Flask AI Microservice, as well as between the Wokwi ESP32 node and Django), while retaining **gRPC + Protocol Buffers** for local development and internal microservice communication.

```mermaid
flowchart LR
    User["User / Browser"] -->|"HTTPS"| Gateway["Django Web Gateway (Vercel Serverless)"]

    subgraph CloudData["Persistent Cloud Storage"]
        Neon["PostgreSQL (Neon)"]
        Cloudinary["Cloudinary Media Storage"]
    end

    Gateway -->|"SQL / ORM (Users, History, SensorData, DeviceHeartbeat)"| Neon
    Gateway -->|"Media Upload / CDN URLs"| Cloudinary

    subgraph AIService["AI Microservice (SnapDeploy Container)"]
        Flask["Flask REST API (/health, /predict/disease, /predict/water)"]
        PyTorch["PyTorch ResNet-18 (CPU, 38 Classes)"]
        InternalGRPC["Internal gRPC Daemon (127.0.0.1:50051)"]
        Flask --> PyTorch
        Flask -.->|"Local / Internal Protobuf"| InternalGRPC
    end

    Gateway -->|"Production: HTTPS REST (POST /predict/disease)"| Flask
    Gateway -.->|"Production Wake: HTTPS POST"| SnapWake["SnapDeploy Public Wake API"]
    Gateway -.->|"Local Dev Only: gRPC (port 50051)"| InternalGRPC

    subgraph EdgeIoT["IoT & Edge Computing (Wokwi ESP32)"]
        ESP32["ESP32 (MicroPython)"]
        DHT22["DHT22 Sensor (GPIO 15)"]
        Soil["Soil Moisture ADC (GPIO 34)"]
        Pump["Water Pump LED (GPIO 2)"]
        Servo["Servo Valve (GPIO 4)"]

        DHT22 -->|"Temp & Humidity"| ESP32
        Soil -->|"Moisture %"| ESP32
        ESP32 -->|"Local Edge Rule: Soil < 30%"| Pump
        ESP32 -->|"Open 90 deg / Close 0 deg"| Servo
    end

    ESP32 -->|"HTTPS POST /api/iot-data/ (X-IoT-Token)"| Gateway
```

### Production vs. Local Communication

- **Production (Vercel + SnapDeploy):** The Django Web Gateway communicates with the AI microservice over **HTTPS REST** (`AI_SERVICE_URL`), and Wokwi ESP32 telemetry is ingested over **HTTPS** (`POST /api/iot-data/`).
- **Local Development:** When `AI_SERVICE_URL` is unset, the Django Gateway falls back to **native gRPC** (`GRPC_AI_HOST`, default `localhost:50051`) defined in `protos/plant.proto`.

---

## Technology Stack

| Layer | Technologies |
| :--- | :--- |
| **Web Gateway** | Python 3.12, Django 5.x, Django REST Framework, Gunicorn, WhiteNoise |
| **AI Microservice** | Python 3.11 (Docker), Flask, PyTorch (`2.5.1` CPU), TorchVision (`0.20.1`), ResNet-18, Pillow, Gunicorn |
| **Inter-Service Protocols** | HTTPS REST API (Production), gRPC & Protocol Buffers (Local / Internal) |
| **Databases & Media** | PostgreSQL (Neon), SQLite (Local/Isolated Tests), `dj-database-url`, `psycopg2-binary`, Cloudinary (`cloudinary`, `django-cloudinary-storage`) |
| **IoT & Edge** | ESP32, MicroPython (`urequests`, `dht`, `machine`, `network`), Wokwi Simulator |
| **Frontend** | HTML5, CSS3, JavaScript, Bootstrap 5, Bootstrap Icons, Font Awesome |
| **Cloud Platforms** | Vercel (Web Gateway), SnapDeploy (AI Container), Neon (PostgreSQL), Cloudinary (Media) |

---

## AI Microservice

Located in `ai_service/`, the AI microservice loads a trained **ResNet-18** convolutional neural network (`plant_disease_resnet18.pth`) on **CPU** (`torch.device('cpu')` when CUDA is unavailable).

- **38-Class Classification:** Classifies leaf images across 38 plant/disease categories (Apple, Blueberry, Cherry, Corn, Grape, Orange, Peach, Bell Pepper, Potato, Raspberry, Soybean, Squash, Strawberry, and Tomato), returning the predicted label, confidence score (`0.0–1.0` and percentage), disease type, and recommended treatment from `disease_info.py`.
- **Preprocessing Pipeline:** Incoming images are converted to RGB, resized to `224x224`, converted to tensors, and normalized with ImageNet statistics (`mean=[0.485, 0.456, 0.406]`, `std=[0.229, 0.224, 0.225]`).
- **REST Endpoints (`ai_service/app.py`):**
  - `GET /` and `GET /health`: Returns service status, device, class count (`38`), and `model_loaded` flag.
  - `POST /predict/disease`: Accepts multipart `image`, raw binary bytes, or JSON `image_base64`.
  - `POST /predict/water`: Accepts `avg_temperature`, `avg_humidity`, and `avg_soil_moisture` and returns `predicted_water_liters`.
- **Automatic Wake & Cold-Start Handling:** Because SnapDeploy puts idle free-tier containers to sleep (returning HTTP `503` with `X-Wake-Page: true`), the Django gateway exposes non-blocking `GET /api/ai/status/` and `POST /api/ai/wake/` endpoints. When sleeping, Django triggers `POST https://snapdeploy.dev/api/public/wake/smartcrop-ai-2290e` (with cache debouncing) and the Analyze page polls `/api/ai/status/` until the model is ready.
- **Optimization Default (Local Heuristic — Edge Mode):** By default (`OPTIMIZATION_USE_REMOTE_AI=false`), `/optimization/` computes the 7-day irrigation forecast locally (`max(0.5, 5.0 + avg_temp * 0.2 - avg_hum * 0.05 - avg_soil * 0.1)`) without waking the SnapDeploy container.

---

## IoT & Edge Computing

The IoT node (`wokwi-code.txt`) runs MicroPython on a simulated **ESP32** in Wokwi:

- **Hardware Mapping:**
  - `DHT22` temperature & air humidity sensor on **GPIO 15**
  - Soil moisture analog sensor (`ADC`, `ATTN_11DB`) on **GPIO 34**
  - Water pump indicator LED on **GPIO 2**
  - Irrigation valve servo motor (`PWM 50Hz`) on **GPIO 4**
- **Local Edge Automation:**
  - Critical soil moisture threshold: **`30.0%`**
  - When `soil_moisture_percent < 30.0`: activates the pump (`GPIO 2 = 1`) and opens the servo valve (`90°`).
  - Otherwise: turns off the pump (`GPIO 2 = 0`) and closes the servo valve (`0°`).
- **Telemetry Transmission & Connectivity:**
  - Sends sensor readings via HTTPS `POST` every **5 seconds** (`time.sleep(5)`) with the `X-IoT-Token` security header.
  - Django updates `DeviceHeartbeat` in PostgreSQL on every valid request (even when identical sensor values are deduplicated by `SensorData`), ensuring consistent state across stateless Vercel instances.
  - If no heartbeat is received within **`IOT_DATA_STALE_TIMEOUT`** (default **`30` seconds**), the dashboard automatically switches to **Interactive Demo Mode** (initial baseline: `26.5°C`, `58%` humidity, `42%` soil moisture). *Note: Demo Mode displays simulated values and never real sensor measurements.*
  - As soon as the ESP32 reconnects and sends a valid payload, the dashboard automatically hides the simulator and returns to **Live IoT Mode** without mixing simulated and live data.

### Interactive IoT Demo Mode (Browser Simulator)

When the ESP32 is disconnected, authenticated users can explore SmartCrop directly from the Dashboard without opening Wokwi or configuring an IoT token:

- **Three Interactive Sliders:** Air Temperature (`-10 °C` to `60 °C`, step `0.5 °C`), Air Humidity (`0 %` to `100 %`, step `1 %`), and Soil Moisture (`0 %` to `100 %`, step `1 %`).
- **Simulated Edge Actuators:** Mirrors the ESP32 Wokwi rule (`soil_moisture < 30 %` → `Simulated Water Pump: ON`, `Simulated Servo Valve: OPEN — 90°`, `Irrigation Required`; `>= 30 %` → `OFF`, `CLOSED — 0°`, `Soil Moisture Sufficient`).
- **Interactive Heuristic Water Estimation:** Dynamically computes **Simulated Water Need** (`Local Heuristic (Edge Mode)`) using the same local formula (`Math.max(0.5, 5.0 + temperature * 0.2 - humidity * 0.05 - soilMoisture * 0.1)`) without calling SnapDeploy.
- **Browser Persistence & Per-User Isolation:** Simulated values are stored strictly client-side in `sessionStorage` keyed by authenticated user ID (`smartcrop_iot_sim_v1_user_<id>`), cleared on logout, synchronized across `/dashbord/` and `/optimization/`, and **never** written to PostgreSQL (`SensorData` / `DeviceHeartbeat`), `History`, or Cloudinary.
- **Automatic Live Data Recovery:** Polling `/api/iot-status/` never resets slider values while offline; when Wokwi reconnects, real telemetry immediately takes precedence, and `Reset Simulation` restores the `26.5 °C / 58 % / 42 %` defaults client-side only.

---

## Project Structure

```text
project_distributed_systems-main/
├── README.md
├── requirements.txt
├── vercel.json
├── wokwi-code.txt                        # ESP32 MicroPython edge & telemetry script
├── protos/
│   ├── plant.proto                       # gRPC service & protobuf definitions
│   ├── plant_pb2.py
│   └── plant_pb2_grpc.py
├── ai_service/
│   ├── Dockerfile                        # Python 3.11-slim + CPU PyTorch + Gunicorn
│   ├── requirements.txt
│   ├── app.py                            # Flask REST API + internal gRPC daemon
│   ├── server.py                         # ResNet-18 model loader & gRPC servicer
│   ├── disease_info.py                   # 38-class disease metadata & treatments
│   ├── plant_disease_resnet18.pth        # Trained PyTorch ResNet-18 weights
│   ├── plant_pb2.py
│   ├── plant_pb2_grpc.py
│   └── model/
│       ├── Crop_desease_model
│       └── Crop_desease_model.ipynb      # Training notebook
└── web_gateway/
    ├── .env.example                      # Environment variable template
    ├── .python-version                   # 3.12
    ├── .vercelignore                     # Excludes venv, local DB, media, unused video
    ├── vercel.json                       # Vercel Python 3.12 serverless build config
    ├── manage.py
    ├── requirements.txt
    ├── distributed_system/
    │   ├── settings.py                   # Hybrid DB, Cloudinary, WhiteNoise, Security
    │   ├── urls.py
    │   ├── wsgi.py
    │   └── asgi.py
    └── base/
        ├── models.py                     # Profile, History, SensorData, DeviceHeartbeat
        ├── views.py                      # Web views, AI proxy, IoT ingest & optimization
        ├── urls.py                       # App routes
        ├── forms.py
        ├── grpc_client.py                # HTTP REST cold-start client & gRPC fallback
        ├── tests.py                      # 87 automated unit & integration tests
        ├── migrations/                   # 0001_initial through 0006_deviceheartbeat
        ├── static/                       # CSS, images, background video
        └── templates/base/               # Django HTML templates
```

---

## Local Installation

### Prerequisites

- Python **3.11** or **3.12**
- `pip` and `venv`
- *(Optional)* Git, PostgreSQL (Neon), Cloudinary account, and Wokwi simulator

### 1. Clone the Repository

```bash
git clone https://github.com/aimane-acn/smartcrop-distributed-system.git
cd smartcrop-distributed-system
```

### 2. Start the AI Microservice (`ai_service/`)

**Windows PowerShell:**
```powershell
cd ai_service
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install --index-url https://download.pytorch.org/whl/cpu torch==2.5.1 torchvision==0.20.1
pip install -r requirements.txt
python app.py
```

**Linux / macOS:**
```bash
cd ai_service
python3 -m venv venv
source venv/bin/activate
pip install --index-url https://download.pytorch.org/whl/cpu torch==2.5.1 torchvision==0.20.1
pip install -r requirements.txt
python app.py
```

> By default, `app.py` starts the Flask HTTP server on port `50051` (or `$PORT`) and the internal gRPC daemon on `127.0.0.1:50051`. You can also run `python server.py` for pure gRPC mode.

### 3. Setup and Start the Django Web Gateway (`web_gateway/`)

**Windows PowerShell:**
```powershell
cd ..\web_gateway
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python manage.py migrate
python manage.py runserver
```

**Linux / macOS:**
```bash
cd ../web_gateway
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python manage.py migrate
python manage.py runserver
```

Access the application at `http://127.0.0.1:8000/`.

### 4. Optional Wokwi ESP32 Setup

1. Open your ESP32 project in Wokwi (MicroPython `1.28.0`) with `DHT22` (`GPIO 15`), soil moisture potentiometer (`GPIO 34`), LED (`GPIO 2`), and servo (`GPIO 4`).
2. Load the script from `wokwi-code.txt`.
3. Replace `IOT_INGEST_TOKEN = "COLLE_TON_TOKEN_ICI"` with your `IOT_INGEST_TOKEN` value (sent automatically via `X-IoT-Token`), and adjust `API_URL` if targeting a local tunnel instead of `https://smartcrop-distributed-system.vercel.app/iot-data/`.

---

## Environment Variables

See `web_gateway/.env.example` for the full template. Never commit real secrets to version control.

| Variable | Description | Example / Placeholder |
| :--- | :--- | :--- |
| `SECRET_KEY` | Django cryptographic secret key (required when `DEBUG=False`) | `replace-with-a-long-random-secret-key` |
| `DEBUG` | Enables Django debug mode (`False` in production) | `True` / `False` |
| `ALLOWED_HOSTS` | Comma-separated allowed hostnames | `your-app.vercel.app` |
| `CSRF_TRUSTED_ORIGINS` | Comma-separated trusted HTTPS origins for CSRF | `https://your-app.vercel.app` |
| `SECURE_SSL_REDIRECT` | Redirect HTTP to HTTPS in production (`False` optional on Vercel edge TLS) | `False` |
| `DATABASE_URL` | PostgreSQL connection URI (Neon); falls back to local SQLite if empty | `postgresql://user:pass@host.neon.tech/neondb?sslmode=require` |
| `CLOUDINARY_CLOUD_NAME` | Cloudinary cloud name for media storage | `your-cloud-name` |
| `CLOUDINARY_API_KEY` | Cloudinary API key | `your-api-key` |
| `CLOUDINARY_API_SECRET` | Cloudinary API secret | `your-api-secret` |
| `HERO_VIDEO_URL` | Optional CDN URL for the home background video | `https://res.cloudinary.com/.../background.mp4` |
| `AI_SERVICE_URL` | Base HTTPS URL of the SnapDeploy AI microservice (uses local gRPC if unset) | `https://smartcrop-ai-2290e.containers.snapdeploy.app` |
| `AI_WAKE_URL` | SnapDeploy public wake endpoint | `https://snapdeploy.dev/api/public/wake/smartcrop-ai-2290e` |
| `AI_WAKE_REQUEST_TIMEOUT` | Timeout (seconds) for the SnapDeploy wake POST call | `10` |
| `AI_COLD_START_TIMEOUT` | Max cold-start wait budget (seconds) for disease prediction | `120` |
| `AI_INFERENCE_TIMEOUT` | Per-request inference timeout (seconds) | `30` |
| `AI_RETRY_INTERVAL` | Polling interval (seconds) during cold start | `5` |
| `AI_STATUS_CHECK_TIMEOUT` | Non-blocking timeout (seconds) for `/health` checks | `4` |
| `OPTIMIZATION_USE_REMOTE_AI` | Keep `false` so `/optimization/` uses the local heuristic without waking SnapDeploy | `false` |
| `IOT_DATA_STALE_TIMEOUT` | Seconds without heartbeat before switching to Demo Mode | `30` |
| `IOT_INGEST_TOKEN` | Secret token required in production (`X-IoT-Token` or `Bearer`) | `replace-with-a-random-iot-device-token` |
| `IOT_ALLOW_UNAUTHENTICATED` | Fail-closed guard for production IoT ingest (keep `false`) | `false` |

---

## API Documentation

### Web Gateway Endpoints (`web_gateway/base/urls.py`)

| Endpoint | Method | Auth | Description |
| :--- | :--- | :--- | :--- |
| `/` | `GET` | Public | Landing page (`home`) |
| `/signup/` | `GET`, `POST` | Public | User registration |
| `/login/`, `/accounts/login/` | `GET`, `POST` | Public | User authentication |
| `/logout/` | `POST` | Authenticated | Session logout (`GET` returns `405`) |
| `/dashbord/` | `GET` | Authenticated | IoT Dashboard (Live Data / Demo Mode) |
| `/analyze/` | `GET`, `POST` | Authenticated | Leaf image upload & disease diagnosis |
| `/history/` | `GET` | Authenticated | Paginated user-scoped diagnostic history |
| `/history/delete/<int:pk>/` | `POST` | Authenticated | Delete a single owned history entry |
| `/history/clear/` | `POST` | Authenticated | Clear all history entries for the current user |
| `/edit-profile/` | `GET`, `POST` | Authenticated | Update user info & Cloudinary avatar |
| `/optimization/` | `GET` | Authenticated | Optimization & IoT Hub (7-day irrigation forecast) |
| `/optimization/reset/` | `POST` | Staff / Superuser | Clear global `SensorData` and `DeviceHeartbeat` (`403` for non-staff) |
| `/api/ai/status/` | `GET` | Authenticated | Non-blocking AI health check (`ready` / `waking_up`) |
| `/api/ai/wake/` | `POST` | Authenticated | Debounced SnapDeploy wake trigger |
| `/api/iot-status/` | `GET` | Authenticated | Current IoT connectivity mode (`live` / `demo`) and latest readings |
| `/api/iot-data/`, `/iot-data/` | `POST` | `X-IoT-Token` / `Bearer` (Prod) | Ingest ESP32 JSON telemetry and update `DeviceHeartbeat` |

**Expected `/api/iot-data/` JSON Payload:**
```json
{
  "device_id": "node_souss_agri_01",
  "sensors": {
    "air_temperature_c": 26.5,
    "air_humidity_percent": 58.0,
    "soil_moisture_percent": 42.0
  }
}
```

### AI Microservice Endpoints (`ai_service/app.py`)

| Endpoint | Method | Payload | Response |
| :--- | :--- | :--- | :--- |
| `/`, `/health` | `GET` | — | `{"status": "healthy", "disease_classes": 38, "model_loaded": true, ...}` |
| `/predict/disease` | `POST` | Multipart `image`, raw bytes, or JSON `image_base64` | `{"prediction": ..., "confidence": ..., "confidence_percent": ..., "result": ..., "disease_type": ..., "treatment": ...}` |
| `/predict/water` | `POST` | JSON `{"avg_temperature", "avg_humidity", "avg_soil_moisture"}` | `{"predicted_water_liters": <float>}` |

---

## Cloud Deployment

SmartCrop is deployed across four complementary free-tier cloud platforms:

- **Vercel:** Serves the stateless Django Web Gateway (`python3.12` serverless runtime) with WhiteNoise static file compression and signed-cookie sessions.
- **SnapDeploy:** Hosts the containerized Flask + PyTorch ResNet-18 microservice (`512 MB` CPU free tier).
- **Neon:** Provides serverless, persistent PostgreSQL storage for users, analysis history, `SensorData`, and `DeviceHeartbeat`.
- **Cloudinary:** Stores profile avatars and uploaded plant images outside ephemeral serverless filesystems.

> **Free-Tier Notice:** All cloud services currently run on free plans subject to provider quotas, memory/execution limits (e.g., 512 MB RAM on SnapDeploy, 50 MB Lambda bundle on Vercel), and automatic sleep policies after inactivity.

---

## Security

The following security mechanisms are implemented in the codebase:

- **Externalized Secrets:** Sensitive credentials (`SECRET_KEY`, `DATABASE_URL`, Cloudinary keys, `IOT_INGEST_TOKEN`) are loaded exclusively via environment variables; production refuses to boot without a valid `SECRET_KEY`.
- **CSRF & Cookie Protection:** Django CSRF protection enabled on web forms, `CSRF_TRUSTED_ORIGINS` configured for HTTPS origins, `HttpOnly` & `SameSite=Lax` cookies, `X_FRAME_OPTIONS='DENY'`, and HTTPS security headers (`HSTS`, `SECURE_PROXY_SSL_HEADER`) enforced when `DEBUG=False`.
- **Authentication & Role Restrictions:** Protected views require `@login_required`; `logout/` enforces `POST` (`405` on `GET`); `/optimization/reset/` is restricted to `is_staff` / `is_superuser` (`403` otherwise).
- **User History Isolation:** History queries, visual numbering, and deletions are strictly scoped to `request.user`.
- **Upload Validation:** `_validate_uploaded_image` enforces file size limits (10 MB max), allowed extensions/MIME types, and `PIL.Image.verify()` integrity checks before calling the AI service.
- **IoT Ingest Authentication:** Constant-time token comparison (`hmac.compare_digest`) via `X-IoT-Token` or `Authorization: Bearer`, finite range validation on sensor values, and fail-closed rejection (`403`) in production if `IOT_INGEST_TOKEN` is unconfigured.

*Disclaimer: This project implements application-level security best practices for an academic/portfolio deployment and has not undergone a formal third-party penetration test or security audit.*

---

## Testing & Validation

- **Automated Test Suite (`web_gateway/base/tests.py`):** **87 tests** covering configuration priority, HTTP/gRPC AI routing, SnapDeploy cold-start wake/status endpoints, user-scoped history visual numbering, IoT Demo/Live switching, persistent `DeviceHeartbeat`, Interactive IoT Demo Mode rendering & isolation, fast Optimization fallback (`Edge Mode`), security hardening, and non-regression. All automated tests run against an isolated in-memory SQLite database with mocked external services.
- **Production Manual Validation:** Verified end-to-end in production on Vercel + SnapDeploy + Neon + Cloudinary + Wokwi (user registration/login/logout, Cloudinary avatar persistence, 38-class ResNet-18 inference with automatic SnapDeploy wake-up, user-scoped history, fast Optimization rendering, secure HTTPS IoT ingestion, local pump/servo automation, and Live/Demo transitions).

---

## Authors & Academic Context

- **Author:** Aimane Achibane
