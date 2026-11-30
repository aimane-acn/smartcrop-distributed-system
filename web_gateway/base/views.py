from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.core.files.storage import FileSystemStorage
from django.core.paginator import Paginator
from django.conf import settings
import os
import hmac
import math
import base64
import grpc
import json
from io import BytesIO
from PIL import Image, UnidentifiedImageError
from django.http import JsonResponse, HttpResponseForbidden, HttpResponseNotAllowed
from django.views.decorators.csrf import csrf_exempt

from django.utils import timezone  # ✅ ajouté

from django.core.cache import cache
from .forms import CustomUserCreationForm, UserUpdateForm, ProfileUpdateForm
from .models import Profile, History, SensorData, DeviceHeartbeat
from .grpc_client import (
    call_predict_disease,
    call_predict_water,
    get_ai_service_url,
    check_ai_service_health,
    wake_ai_service,
    get_inference_timeout
)

from . import plant_pb2
from . import plant_pb2_grpc


# --- BASIC VIEWS ---

def home(request):
    return render(request, 'base/home.html', {
        "hero_video_url": getattr(settings, "HERO_VIDEO_URL", ""),
    })


def signup(request):
    if request.method == 'POST':
        form = CustomUserCreationForm(request.POST, request.FILES)
        if form.is_valid():
            form.save()
            return redirect('login')
    else:
        form = CustomUserCreationForm()
    return render(request, 'base/signup.html', {'form': form})


def login_view(request):
    if request.method == "POST":
        form = AuthenticationForm(data=request.POST)
        if form.is_valid():
            login(request, form.get_user())
            return redirect("dashbord")
    else:
        form = AuthenticationForm()
    return render(request, 'base/login.html', {"form": form})


def logout_view(request):
    if request.method == "POST":
        logout(request)
        return redirect("home")
    return HttpResponseNotAllowed(["POST"])


# --- IOT DEMO CONFIGURATION & STATUS HELPERS ---

IOT_DEMO_VALUES = {
    "temperature": 26.5,
    "humidity": 58.0,
    "soil_moisture": 42.0,
}

IOT_CACHE_HEARTBEAT_PREFIX = "iot_device_last_seen_"
IOT_GLOBAL_LAST_SEEN_KEY = "iot_device_last_seen_global"


def get_iot_stale_timeout():
    """Returns the inactivity timeout threshold (in seconds) for declaring IoT disconnected."""
    try:
        return float(os.getenv("IOT_DATA_STALE_TIMEOUT", 30))
    except (ValueError, TypeError):
        return 30.0


def get_iot_telemetry_state():
    """
    Evaluates IoT device connectivity using persistent PostgreSQL timestamps
    (DeviceHeartbeat + SensorData) so state is shared across all serverless
    Vercel instances:
    - Live IoT Mode: if fresh heartbeat/data received within IOT_DATA_STALE_TIMEOUT seconds.
    - Demo Mode: if no data exists, or if last reception is older than timeout.
    Returns:
      is_live (bool),
      data (dict with temperature, humidity, soil_moisture),
      last_seen (datetime or None),
      device_id (str or None)
    """
    stale_timeout = get_iot_stale_timeout()
    now = timezone.now()

    latest_record = SensorData.objects.order_by('-timestamp').first()
    latest_heartbeat = DeviceHeartbeat.objects.order_by('-last_seen').first()

    last_seen_dt = None
    if latest_heartbeat and latest_heartbeat.last_seen:
        last_seen_dt = latest_heartbeat.last_seen

    if latest_record and latest_record.timestamp:
        if not last_seen_dt or latest_record.timestamp > last_seen_dt:
            last_seen_dt = latest_record.timestamp

    # Check freshness
    is_live = False
    if last_seen_dt:
        elapsed = (now - last_seen_dt).total_seconds()
        if elapsed <= stale_timeout:
            is_live = True

    active_device_id = (
        latest_record.device_id if latest_record
        else (latest_heartbeat.device_id if latest_heartbeat else None)
    )

    if is_live and latest_record:
        return True, {
            "temperature": round(latest_record.temperature, 1),
            "humidity": round(latest_record.humidity, 1),
            "soil_moisture": round(latest_record.soil_moisture, 1),
        }, last_seen_dt, active_device_id
    else:
        # Demo mode: realistic, constant values without saving to DB
        return False, {
            "temperature": IOT_DEMO_VALUES["temperature"],
            "humidity": IOT_DEMO_VALUES["humidity"],
            "soil_moisture": IOT_DEMO_VALUES["soil_moisture"],
        }, last_seen_dt, active_device_id


# --- DASHBOARD (LATEST DATA) ---

@login_required
def dashbord(request):
    profile, _ = Profile.objects.get_or_create(user=request.user)
    is_live, telemetry, last_seen, device_id = get_iot_telemetry_state()

    class TelemetryObject:
        def __init__(self, t, h, s):
            self.temperature = t
            self.humidity = h
            self.soil_moisture = s

    sensor_display = TelemetryObject(
        telemetry["temperature"],
        telemetry["humidity"],
        telemetry["soil_moisture"]
    )

    return render(request, 'base/dashbord.html', {
        "profile": profile,
        "latest_sensor": sensor_display,
        "is_live_iot": is_live,
        "last_seen": last_seen,
        "device_id": device_id,
        "demo_values": IOT_DEMO_VALUES,
    })


@login_required
def iot_status(request):
    """
    Lightweight, non-blocking asynchronous endpoint for Dashboard polling (every 5s).
    Only checks IoT status and latest readings.
    NEVER interacts with or wakes the AI microservice.
    Returns JSON with no-cache headers.
    """
    is_live, telemetry, last_seen, device_id = get_iot_telemetry_state()
    response = JsonResponse({
        "is_live": is_live,
        "mode": "live" if is_live else "demo",
        "temperature": telemetry["temperature"],
        "humidity": telemetry["humidity"],
        "soil_moisture": telemetry["soil_moisture"],
        "device_id": device_id,
        "last_seen": last_seen.isoformat() if last_seen else None
    })
    response["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    return response


# --- AI MICROSERVICE STATUS (NON-BLOCKING) ---

@login_required
def ai_status(request):
    """
    Lightweight, non-blocking status check for the AI microservice.
    Never accepts an arbitrary remote URL from the user.
    Performs a single fast check (3-4s timeout), NO sleep loops.
    Returns JSON with no-cache headers and indicates if wake trigger is needed.
    """
    ai_url = get_ai_service_url()

    if not ai_url:
        # Local gRPC mode active
        data = {
            "status": "ready",
            "state": "ready",
            "mode": "grpc",
            "message": "Local gRPC service mode active",
            "model_loaded": True,
            "needs_wake": False
        }
    else:
        is_healthy, state, h_data, message, needs_wake = check_ai_service_health(ai_url, timeout=3.5)
        data = {
            "status": state,  # "ready", "waking_up", or "unavailable"
            "state": state,
            "mode": "http_rest",
            "message": message,
            "needs_wake": needs_wake,
            "model_loaded": bool(h_data and h_data.get("model_loaded")) if h_data else False
        }
        if h_data and isinstance(h_data, dict):
            data["device"] = h_data.get("device", "unknown")

    response = JsonResponse(data)
    response["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    response["Pragma"] = "no-cache"
    response["Expires"] = "0"
    return response


# --- AI MICROSERVICE WAKE (DEBOUNCED CSRF POST) ---

AI_WAKE_DEBOUNCE_KEY = "ai_wake_request_in_progress"
AI_WAKE_DEBOUNCE_TTL = 20  # seconds

@login_required
def ai_wake(request):
    """
    Triggers SnapDeploy public wake API to wake up the cold container.
    Requires authenticated user and POST method with CSRF protection.
    Protected by a 20-second server-side cache debounce lock to prevent duplicate
    wake bursts from client retries or multiple browser tabs.
    """
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed. POST required."}, status=405)

    # Check server-side debounce lock
    if cache.get(AI_WAKE_DEBOUNCE_KEY):
        return JsonResponse({
            "status": "already_waking",
            "message": "Wake request already sent recently. Container is waking up.",
            "success": True
        })

    success, status_val, message = wake_ai_service()

    if success or status_val == "rate_limited":
        # Set cache lock to debounce for 20 seconds
        cache.set(AI_WAKE_DEBOUNCE_KEY, True, timeout=AI_WAKE_DEBOUNCE_TTL)
        return JsonResponse({
            "status": "initiated",
            "wake_status": status_val,
            "message": message,
            "success": True
        })
    elif status_val == "usage_limit":
        return JsonResponse({
            "status": "usage_limit",
            "wake_status": status_val,
            "message": message,
            "success": False
        }, status=402)
    elif status_val == "forbidden":
        return JsonResponse({
            "status": "forbidden",
            "wake_status": status_val,
            "message": message,
            "success": False
        }, status=403)
    else:
        return JsonResponse({
            "status": "failed",
            "wake_status": status_val,
            "message": message,
            "success": False
        }, status=502)


# --- ANALYZE IMAGE (gRPC / HTTP REST) ---

MAX_UPLOAD_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB
ALLOWED_IMAGE_CONTENT_TYPES = {
    "image/jpeg", "image/jpg", "image/png", "image/webp", "image/avif", "image/gif", "image/bmp"
}


def _validate_uploaded_image(uploaded_file):
    """Validates uploaded image size, MIME type, and actual image binary content."""
    if uploaded_file.size is not None and uploaded_file.size > MAX_UPLOAD_IMAGE_BYTES:
        return None, "Image file is too large (maximum 10 MB allowed)."

    c_type = (getattr(uploaded_file, "content_type", None) or "").lower()
    if c_type and not c_type.startswith("image/"):
        return None, "Invalid file type. Please upload a valid image file (JPEG, PNG, WEBP)."

    uploaded_file.seek(0)
    image_bytes = uploaded_file.read()
    if not image_bytes:
        return None, "Uploaded image file is empty."
    if len(image_bytes) > MAX_UPLOAD_IMAGE_BYTES:
        return None, "Image file is too large (maximum 10 MB allowed)."

    try:
        with Image.open(BytesIO(image_bytes)) as img:
            img.verify()
    except (UnidentifiedImageError, Exception):
        return None, "The uploaded file is not a valid or supported image."

    uploaded_file.seek(0)
    return image_bytes, None


@login_required
def analyze_image(request):
    image_url = None
    result = None
    disease_type = None
    treatment = None
    is_success = False
    error_message = None
    status_code = 200

    if request.method == "POST" and request.FILES.get("image"):
        image = request.FILES["image"]

        image_bytes, validation_error = _validate_uploaded_image(image)
        if validation_error:
            error_message = validation_error
            status_code = 400
        else:
            # 1. Base64 Preview: Provides instant visual preview in the browser even on error
            try:
                encoded = base64.b64encode(image_bytes).decode('utf-8')
                c_type = getattr(image, 'content_type', None) or 'image/jpeg'
                image_url = f"data:{c_type};base64,{encoded}"
            except Exception as e:
                print("[Base64 Warning]:", e)

            # 2. Call AI prediction service (with inference timeout, frontend ensured service is ready)
            success, ai_data, error_msg = call_predict_disease(image_bytes, timeout=get_inference_timeout())

            if success and ai_data and isinstance(ai_data, dict) and ("prediction" in ai_data or "result" in ai_data):
                result = ai_data.get("result")
                disease_type = ai_data.get("disease_type")
                treatment = ai_data.get("treatment")
                is_success = True

                # 3. Persistent Storage in History: ONLY for successful predictions
                image.seek(0)
                try:
                    history_record = History.objects.create(
                        user=request.user,
                        image=image,  # Pass the UploadedFile object!
                        result=result,
                        disease_type=disease_type,
                        treatment=treatment
                    )
                    # Use persistent storage URL if available
                    if history_record.image and hasattr(history_record.image, 'url'):
                        image_url = history_record.image.url
                except Exception as e:
                    print("[History Save Error]:", e)
            else:
                # FAILURE CASE: Do NOT save failed predictions in History
                is_success = False
                result = None
                disease_type = None
                treatment = None
                error_message = error_msg or (
                    "The AI prediction service is currently unavailable or waking from cold sleep. "
                    "Please wait a moment and try again."
                )
                if error_msg:
                    print(f"[Analyze Image Error] {error_msg}")

    profile, _ = Profile.objects.get_or_create(user=request.user)
    return render(request, 'base/analyze.html', {
        "result": result,
        "disease_type": disease_type,
        "treatment": treatment,
        "image_url": image_url,
        "profile": profile,
        "is_success": is_success,
        "error_message": error_message,
    }, status=status_code)


# --- HISTORY ---

@login_required
def history(request):
    """
    Renders user's history with custom per-user visual numbering.
    Chronological order (oldest to newest):
      First analysis ever = ID: #1
      Second analysis = ID: #2
      ...
    Display order is newest first (-created_at, -id), but visual ID
    reflects each record's 1-based chronological index for THIS user.
    Handles pagination seamlessly (paginator.count - offset).
    """
    user_items = History.objects.filter(user=request.user).order_by('-created_at', '-id')
    total_count = user_items.count()
    profile, _ = Profile.objects.get_or_create(user=request.user)

    paginator = Paginator(user_items, 5)
    page = request.GET.get('page')
    items_page = paginator.get_page(page)

    # Calculate deterministic visual index for each item on the current page:
    # On page 1 (5 items out of 9): start_idx = 9. Items get 9, 8, 7, 6, 5
    # On page 2 (4 items out of 9): start_idx = 4. Items get 4, 3, 2, 1
    # Chronological earliest item always has user_visual_id = 1!
    page_start_index = total_count - items_page.start_index() + 1 if total_count > 0 else 0
    for idx, item in enumerate(items_page):
        item.user_visual_id = page_start_index - idx

    return render(request, "base/history.html", {
        "items": items_page,
        "profile": profile,
    })


@login_required
def delete_history(request, pk):
    """
    Deletes a specific history record belonging to the authenticated user.
    Preserves real PostgreSQL primary key for lookup and deletion.
    """
    item = get_object_or_404(History, id=pk, user=request.user)
    if request.method == "POST":
        item.delete()
    return redirect("history")


@login_required
def clear_all_history(request):
    """
    Deletes all history records ONLY for the authenticated user.
    Never deletes records belonging to other users.
    Never resets database sequences or alters PostgreSQL sequence counters.
    Subsequent analyses for this user will naturally display ID: #1 visually.
    """
    if request.method == "POST":
        History.objects.filter(user=request.user).delete()
    return redirect("history")


# --- PROFILE ---

@login_required
def edit_profile(request):
    user = request.user
    profile, _ = Profile.objects.get_or_create(user=user)

    if request.method == "POST":
        user_form = UserUpdateForm(request.POST, instance=user)
        profile_form = ProfileUpdateForm(request.POST, request.FILES, instance=profile)

        if user_form.is_valid() and profile_form.is_valid():
            user_form.save()
            profile_form.save()
            return redirect("dashbord")
    else:
        user_form = UserUpdateForm(instance=user)
        profile_form = ProfileUpdateForm(instance=profile)

    return render(request, "base/edit_profile.html", {
        "user_form": user_form,
        "profile_form": profile_form
    })


# =========================================================
# ✅ FIXED IoT ENDPOINT (ANTI-DUPLICATES + PERSISTENT HEARTBEAT + TOKEN AUTH)
# =========================================================

def _extract_iot_token(request):
    """Extracts token from Authorization: Bearer <token> or X-IoT-Token header."""
    auth_header = request.headers.get("Authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return request.headers.get("X-IoT-Token", "").strip()


def _parse_finite_float(val, min_val, max_val):
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num < min_val or num > max_val:
        return None
    return num


@csrf_exempt
def iot_data_ingest(request):
    """
    Endpoint for ESP32/Wokwi to send sensor data (filtered).
    Preserves exact JSON format, sensor keys, and deduplication logic.
    Supports configurable token authentication (IOT_INGEST_TOKEN) and updates
    persistent PostgreSQL DeviceHeartbeat so repeating identical measurements
    maintain Live IoT Mode across all serverless Vercel instances.
    """
    if request.method != 'POST':
        return JsonResponse(
            {"status": "error", "message": "Only POST allowed"},
            status=405
        )

    # Token authentication check
    expected_token = os.environ.get("IOT_INGEST_TOKEN", "").strip()
    if expected_token:
        provided_token = _extract_iot_token(request)
        if not provided_token or not hmac.compare_digest(provided_token, expected_token):
            return JsonResponse(
                {"status": "error", "message": "Invalid or missing IoT ingest token"},
                status=401
            )
    elif not settings.DEBUG and not getattr(settings, "IS_TESTING", False):
        allow_unauth = os.environ.get("IOT_ALLOW_UNAUTHENTICATED", "").strip().lower() in ("true", "1", "yes")
        if not allow_unauth:
            return JsonResponse(
                {"status": "error", "message": "IoT ingest authentication is required in production"},
                status=403
            )

    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            return JsonResponse({"status": "error", "message": "Invalid JSON object"}, status=400)

        device_id = data.get('device_id')
        if not isinstance(device_id, str) or not device_id.strip() or len(device_id.strip()) > 100:
            return JsonResponse({"status": "error", "message": "Invalid device_id"}, status=400)
        device_id = device_id.strip()

        sensors = data.get('sensors')
        if not isinstance(sensors, dict):
            return JsonResponse({"status": "error", "message": "Missing sensors object"}, status=400)

        new_temp = _parse_finite_float(sensors.get('air_temperature_c'), -50.0, 100.0)
        new_hum = _parse_finite_float(sensors.get('air_humidity_percent'), 0.0, 100.0)
        new_soil = _parse_finite_float(sensors.get('soil_moisture_percent'), 0.0, 100.0)

        if new_temp is None or new_hum is None or new_soil is None:
            return JsonResponse(
                {"status": "error", "message": "Invalid or out-of-range sensor values"},
                status=400
            )

        # Update persistent PostgreSQL heartbeat (even if values are identical/deduplicated)
        DeviceHeartbeat.objects.update_or_create(
            device_id=device_id,
            defaults={"last_seen": timezone.now()}
        )

        # 🔥 Get last record for this device
        last = SensorData.objects.filter(
            device_id=device_id
        ).order_by('-timestamp').first()

        # 🚫 Ignore database insertion if nothing changed
        if last:
            if (
                abs(last.temperature - new_temp) < 0.1 and
                abs(last.humidity - new_hum) < 0.1 and
                abs(last.soil_moisture - new_soil) < 0.1
            ):
                return JsonResponse({
                    "status": "ignored",
                    "message": "No significant change"
                })

        # 💾 Save only if changed
        SensorData.objects.create(
            device_id=device_id,
            temperature=new_temp,
            humidity=new_hum,
            soil_moisture=new_soil
        )

        return JsonResponse({"status": "saved"})

    except Exception as e:
        return JsonResponse(
            {"status": "error", "message": str(e)},
            status=400
        )


# --- OPTIMIZATION DASHBOARD ---

@login_required
def optimization_dashboard(request):
    """
    Renders Optimization & IoT Hub immediately (< 50ms) using the local
    heuristic water calculation. Never waits on Cold Start and never wakes
    SnapDeploy automatically.
    """
    sensor_history = SensorData.objects.all().order_by('-timestamp')[:10]

    if sensor_history:
        avg_temp = sum(s.temperature for s in sensor_history) / len(sensor_history)
        avg_hum = sum(s.humidity for s in sensor_history) / len(sensor_history)
        avg_soil = sum(s.soil_moisture for s in sensor_history) / len(sensor_history)
    else:
        avg_temp, avg_hum, avg_soil = 25.0, 50.0, 40.0

    # 1. Local Heuristic Linear Regression Formula (7-day forecast in Liters):
    # base_water = 5.0L + (Temp * 0.2) - (Hum * 0.05) - (Moisture * 0.1)
    base_water = 5.0
    temp_factor = avg_temp * 0.2
    humidity_factor = avg_hum * 0.05
    moisture_factor = avg_soil * 0.1
    calculated_water = round(max(0.5, base_water + temp_factor - humidity_factor - moisture_factor), 2)
    predicted_water = calculated_water
    prediction_source = "local_heuristic"

    # 2. Optional remote AI prediction ONLY if explicitly enabled (disabled by default to avoid waking SnapDeploy)
    use_remote_ai = os.environ.get("OPTIMIZATION_USE_REMOTE_AI", "false").strip().lower() in ("true", "1", "yes")
    if use_remote_ai:
        success, liters, error_msg = call_predict_water(avg_temp, avg_hum, avg_soil, timeout=1.5)
        if success and liters is not None and liters > 0:
            predicted_water = liters
            prediction_source = "ai_service"
        elif error_msg:
            print(f"[Optimization] Using local heuristic water formula (AI unavailable: {error_msg})")

    is_live, _, _, _ = get_iot_telemetry_state()
    profile, _ = Profile.objects.get_or_create(user=request.user)
    return render(request, 'base/optimization.html', {
        'sensor_history': sensor_history,
        'predicted_water': predicted_water,
        'prediction_source': prediction_source,
        'is_ai_prediction': (prediction_source == "ai_service"),
        'is_live_iot': is_live,
        'avg_temp': round(avg_temp, 1),
        'avg_hum': round(avg_hum, 1),
        'avg_soil': round(avg_soil, 1),
        'profile': profile
    })


# --- RESET DATA (ADMIN ONLY) ---

@login_required
def reset_iot_data(request):
    if not (request.user.is_staff or request.user.is_superuser):
        return HttpResponseForbidden("Administrator privileges are required to reset global IoT telemetry data.")
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    SensorData.objects.all().delete()
    DeviceHeartbeat.objects.all().delete()
    return redirect('optimization')