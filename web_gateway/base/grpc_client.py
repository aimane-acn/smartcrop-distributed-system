"""
SmartCrop AI Client with Cold Start Handling & Dual Protocol Support.
Supports both:
  1. HTTPS/HTTP REST API (via AI_SERVICE_URL - primary for Render / SnapDeploy / Vercel cloud architecture).
     - Handles cold starts (HTTP 502/503/504, temporary network errors) with configurable retry budget.
     - Validates /health endpoint (status='healthy', model_loaded=true).
  2. Native gRPC Channel (via GRPC_AI_HOST - for local development or direct gRPC deployments).
Preserves the exact function interfaces required by Django views.
"""

import os
import time
import json
import logging
import requests
import grpc
from . import plant_pb2
from . import plant_pb2_grpc

logger = logging.getLogger("SmartCrop-AIClient")


# =========================================================
# CONFIGURATION & HELPERS FOR CLOUD COLD START & WAKE API
# =========================================================

def get_ai_service_url():
    """Returns the normalized AI HTTP Service URL or None."""
    raw_url = os.environ.get('AI_SERVICE_URL', '').strip()
    if not raw_url:
        return None
    # Normalize: strip trailing slashes
    clean_url = raw_url.rstrip('/')
    if not clean_url.startswith('http://') and not clean_url.startswith('https://'):
        clean_url = f"https://{clean_url}"
    return clean_url


def get_ai_wake_url():
    """Returns the configured public container wake URL (e.g. SnapDeploy wake endpoint)."""
    raw_url = os.environ.get('AI_WAKE_URL', '').strip()
    return raw_url if raw_url else None


def get_wake_request_timeout():
    """Configurable timeout for wake request in seconds (default: 10s)."""
    try:
        return float(os.environ.get('AI_WAKE_REQUEST_TIMEOUT', 10.0))
    except (ValueError, TypeError):
        return 10.0


def get_cold_start_timeout():
    """
    Configurable maximum time to wait during cold start (default: 120s).
    Prioritizes AI_COLD_START_TIMEOUT environment variable.
    """
    try:
        return float(os.environ.get('AI_COLD_START_TIMEOUT', 120.0))
    except (ValueError, TypeError):
        return 120.0


def get_inference_timeout():
    """
    Configurable timeout for inference execution once service is ready (default: 30s).
    Prioritizes AI_INFERENCE_TIMEOUT environment variable.
    """
    try:
        return float(os.environ.get('AI_INFERENCE_TIMEOUT', 30.0))
    except (ValueError, TypeError):
        return 30.0


def get_retry_interval():
    """Configurable delay between cold start retry attempts (default: 5s)."""
    try:
        return float(os.environ.get('AI_RETRY_INTERVAL', 5.0))
    except (ValueError, TypeError):
        return 5.0


def get_status_check_timeout():
    """Configurable timeout for single health status check (default: 4s)."""
    try:
        return float(os.environ.get('AI_STATUS_CHECK_TIMEOUT', 4.0))
    except (ValueError, TypeError):
        return 4.0


def resolve_cold_start_budget(timeout=None):
    """
    Resolves the cold start waiting budget with strict configuration priority:
    1. If AI_COLD_START_TIMEOUT is explicitly set in os.environ, it ALWAYS takes precedence.
    2. Otherwise, if an explicit timeout argument was provided by the caller, use it.
    3. Otherwise, use default get_cold_start_timeout() (120s).
    """
    env_val = os.environ.get('AI_COLD_START_TIMEOUT')
    if env_val:
        try:
            return float(env_val)
        except (ValueError, TypeError):
            pass
    if timeout is not None:
        try:
            return float(timeout)
        except (ValueError, TypeError):
            pass
    return get_cold_start_timeout()


def wake_ai_service(wake_url=None, timeout=None):
    """
    Sends an explicit POST request to the public wake endpoint (e.g. SnapDeploy wake API).
    Reproduces the validated curl command: POST with Content-Type: application/json.
    Handles HTTP 200, 429 (rate-limit), 402 (usage limit), 403, and network errors.
    Returns a 3-tuple: (success: bool, wake_status: str, message: str)
    """
    target_url = wake_url or get_ai_wake_url()
    if not target_url:
        logger.info("[AI Wake] AI_WAKE_URL is not configured; skipping wake trigger.")
        return False, "not_configured", "AI_WAKE_URL is not configured"

    if timeout is None:
        timeout = get_wake_request_timeout()

    headers = {
        'Content-Type': 'application/json',
        'User-Agent': 'SmartCrop-Django-Gateway/2.0 (WakeClient)',
        'Accept': 'application/json'
    }

    t0 = time.monotonic()
    try:
        logger.info(f"[AI Wake] Triggering container wake at {target_url} (timeout: {timeout:.1f}s)...")
        resp = requests.post(target_url, headers=headers, timeout=timeout)
        duration = time.monotonic() - t0

        if resp.status_code == 200:
            try:
                data = resp.json()
            except (ValueError, json.JSONDecodeError):
                data = {}

            status_val = data.get("status", "STARTING")
            msg = data.get("message", "Container wake initiated")
            logger.info(
                f"[AI Wake Success] Wake triggered in {duration:.2f}s | "
                f"Status: {status_val} | Message: {msg}"
            )
            return True, status_val, msg

        elif resp.status_code == 429:
            err_msg = "Wake rate limit reached (HTTP 429). A wake request was already recently sent."
            logger.warning(f"[AI Wake Rate Limited] Status: 429 | Duration: {duration:.2f}s | {err_msg}")
            return False, "rate_limited", err_msg

        elif resp.status_code == 402:
            err_msg = "Compute/usage limit reached on container provider (HTTP 402 Payment Required)."
            logger.error(f"[AI Wake Limit] Status: 402 | Duration: {duration:.2f}s | {err_msg}")
            return False, "usage_limit", err_msg

        elif resp.status_code == 403:
            err_msg = "Wake request forbidden (HTTP 403). Verify container permissions."
            logger.error(f"[AI Wake Forbidden] Status: 403 | Duration: {duration:.2f}s | {err_msg}")
            return False, "forbidden", err_msg

        elif resp.status_code == 404:
            err_msg = "Wake endpoint not found (HTTP 404). Verify AI_WAKE_URL."
            logger.error(f"[AI Wake Not Found] Status: 404 | Duration: {duration:.2f}s | {err_msg}")
            return False, "not_found", err_msg

        else:
            err_msg = f"Wake API returned HTTP {resp.status_code}"
            logger.warning(f"[AI Wake Warning] Status: {resp.status_code} | Duration: {duration:.2f}s | {err_msg}")
            return False, "failed", err_msg

    except requests.exceptions.Timeout:
        duration = time.monotonic() - t0
        err_msg = f"Wake request timed out after {duration:.2f}s"
        logger.warning(f"[AI Wake Timeout] {err_msg}")
        return False, "timeout", err_msg

    except requests.exceptions.RequestException as e:
        duration = time.monotonic() - t0
        err_msg = f"Wake network error after {duration:.2f}s: {str(e)}"
        logger.error(f"[AI Wake Network Error] {err_msg}")
        return False, "network_error", err_msg


def check_ai_service_health(base_url, timeout=None):
    """
    Performs a single, non-blocking check to the /health endpoint of the AI microservice.
    Logs each check attempt, its exact duration, and the reason for failure.
    
    Returns a 5-tuple:
      (is_healthy: bool, state: str, data: dict|None, message: str, needs_wake: bool)
      state can be: 'ready', 'waking_up', or 'unavailable'.
      needs_wake is True when SnapDeploy indicates container is sleeping (e.g. X-Wake-Page: true).
    """
    if timeout is None:
        timeout = get_status_check_timeout()

    health_url = f"{base_url}/health"
    t0 = time.monotonic()

    try:
        headers = {
            'User-Agent': 'SmartCrop-Django-Gateway/2.0 (HealthCheck)',
            'Accept': 'application/json, text/html;q=0.9'
        }
        resp = requests.get(health_url, timeout=timeout, headers=headers)
        duration = time.monotonic() - t0
        content_type = resp.headers.get("content-type", "").lower()
        body_snippet = resp.text[:300].strip()

        # Check for SnapDeploy wake-up markers
        x_wake_page = resp.headers.get("x-wake-page", "").strip().lower() == "true"
        is_html = "text/html" in content_type or "<html" in body_snippet.lower()
        is_sleeping_page = x_wake_page or is_html or ("wake" in body_snippet.lower() and resp.status_code in (502, 503, 504))

        if is_sleeping_page or resp.status_code in (502, 503, 504):
            # Container is in cold sleep or waking up
            reason = "SnapDeploy X-Wake-Page" if x_wake_page else ("SnapDeploy waking up page" if is_html else f"HTTP {resp.status_code}")
            logger.info(
                f"[AI Health Check] Status: {resp.status_code} | Duration: {duration:.2f}s | "
                f"State: Waking up ({reason}) | Needs wake: {is_sleeping_page}"
            )
            return False, "waking_up", None, f"AI microservice is waking up (HTTP {resp.status_code})", is_sleeping_page

        if resp.status_code != 200:
            logger.warning(
                f"[AI Health Check] Status: {resp.status_code} | Duration: {duration:.2f}s | "
                f"State: Unavailable"
            )
            return False, "unavailable", None, f"Health check returned HTTP {resp.status_code}", False

        try:
            data = resp.json()
        except (ValueError, json.JSONDecodeError):
            logger.warning(
                f"[AI Health Check] Status: 200 | Duration: {duration:.2f}s | "
                f"State: Waking up (non-JSON response)"
            )
            return False, "waking_up", None, "Non-JSON response received during container initialization", False

        if isinstance(data, dict):
            status = data.get("status")
            model_loaded = data.get("model_loaded")
            if status == "healthy" and model_loaded is True:
                logger.info(
                    f"[AI Health Check] Status: 200 | Duration: {duration:.2f}s | "
                    f"State: Ready (model_loaded=True, device={data.get('device')})"
                )
                return True, "ready", data, "AI microservice is ready and model is loaded", False
            else:
                logger.info(
                    f"[AI Health Check] Status: 200 | Duration: {duration:.2f}s | "
                    f"State: Waking up (model_loaded={model_loaded})"
                )
                return False, "waking_up", data, f"Model still loading (status={status}, model_loaded={model_loaded})", False

        return False, "unavailable", None, "Invalid health response format", False

    except requests.exceptions.Timeout:
        duration = time.monotonic() - t0
        logger.warning(
            f"[AI Health Check] Timeout after {duration:.2f}s | State: Waking up (container slow/starting)"
        )
        return False, "waking_up", None, f"Health check timed out after {timeout:.1f}s (service waking up)", True

    except requests.exceptions.ConnectionError as ce:
        duration = time.monotonic() - t0
        logger.warning(
            f"[AI Health Check] Connection error after {duration:.2f}s: {ce} | State: Waking up"
        )
        return False, "waking_up", None, "Connection failed: service may be booting or unreachable", True

    except Exception as e:
        duration = time.monotonic() - t0
        logger.error(
            f"[AI Health Check] Unexpected error after {duration:.2f}s: {e} | State: Unavailable"
        )
        return False, "unavailable", None, f"Unexpected health check error: {str(e)}", False


def wait_for_ai_service_ready(base_url, budget_seconds=None, retry_interval=None):
    """
    Polls /health until the AI microservice is ready (model_loaded=True)
    or until the global budget is exhausted.
    If SnapDeploy indicates container is sleeping, automatically triggers
    wake_ai_service() once.
    Returns: (is_ready: bool, message: str)
    """
    if budget_seconds is None:
        budget_seconds = resolve_cold_start_budget()
    if retry_interval is None:
        retry_interval = get_retry_interval()

    start_time = time.monotonic()
    deadline = start_time + max(budget_seconds, 1.0)
    attempts = 0
    wake_triggered = False

    logger.info(
        f"[AI Cold Start] Waiting for microservice to wake up at {base_url} "
        f"(budget: {budget_seconds:.1f}s, interval: {retry_interval:.1f}s)..."
    )

    while time.monotonic() < deadline:
        attempts += 1
        elapsed = time.monotonic() - start_time
        remaining = max(0.1, deadline - time.monotonic())
        check_timeout = min(get_status_check_timeout(), remaining)

        is_healthy, state, h_data, h_err, needs_wake = check_ai_service_health(base_url, timeout=check_timeout)
        if is_healthy:
            logger.info(
                f"[AI Cold Start] Microservice is now healthy and model is loaded "
                f"after {elapsed:.1f}s ({attempts} attempts)!"
            )
            return True, f"Service became ready in {elapsed:.1f}s"

        # Auto-trigger wake endpoint if sleeping and not yet triggered
        if needs_wake and not wake_triggered:
            wake_triggered = True
            logger.info("[AI Cold Start] Triggering SnapDeploy public wake endpoint...")
            wake_ai_service()

        logger.info(
            f"[AI Cold Start] Attempt {attempts} failed ({h_err}). "
            f"Elapsed: {elapsed:.1f}s / Budget: {budget_seconds:.1f}s. Retrying in {retry_interval:.1f}s..."
        )

        # Sleep respecting the deadline budget
        remaining_after_check = deadline - time.monotonic()
        if remaining_after_check <= 0:
            break
        time.sleep(min(retry_interval, remaining_after_check))

    total_elapsed = time.monotonic() - start_time
    err_msg = f"AI microservice did not wake up within {budget_seconds:.1f}s (elapsed: {total_elapsed:.1f}s, {attempts} attempts)"
    logger.error(f"[AI Cold Start Timeout] {err_msg}")
    return False, err_msg


# =========================================================
# 1. HTTP REST CLIENT (SNAPDEPLOY / RENDER / VERCEL)
# =========================================================

def _safe_parse_json(response):
    """
    Safely parses JSON from a requests.Response object.
    Rejects HTML error pages (e.g. SnapDeploy wake-up screen).
    Returns (data: dict|None, error: str|None).
    """
    content_type = response.headers.get("content-type", "").lower()
    if "text/html" in content_type or "<html" in response.text.lower():
        return None, "Response is HTML, not JSON (server may be in cold start wake-up phase)"
    try:
        return response.json(), None
    except (ValueError, json.JSONDecodeError):
        return None, f"Failed to parse JSON response: {response.text[:200]}"


def call_predict_disease_http(base_url, image_bytes, timeout=None):
    """
    Calls the HTTP endpoint /predict/disease with robust cold-start retry handling.
    Retries on HTTP 502, 503, 504 and transient network/timeout errors within global budget.
    Does NOT retry client errors (400, 401, 403, 404).
    Uses resolve_cold_start_budget(timeout) to strictly respect AI_COLD_START_TIMEOUT.
    """
    url = f"{base_url}/predict/disease"
    budget = resolve_cold_start_budget(timeout)
    retry_interval = get_retry_interval()
    inference_timeout = get_inference_timeout()

    start_time = time.monotonic()
    deadline = start_time + budget
    attempts = 0

    while time.monotonic() < deadline:
        attempts += 1
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break

        req_timeout = min(remaining, inference_timeout)

        try:
            files = {'image': ('specimen.jpg', image_bytes, 'image/jpeg')}
            response = requests.post(url, files=files, timeout=req_timeout)

            # Success case
            if response.status_code == 200:
                data, parse_err = _safe_parse_json(response)
                if parse_err:
                    logger.warning(f"[AI HTTP Warning] 200 OK received but {parse_err}. Re-checking service...")
                    time_left = deadline - time.monotonic()
                    if time_left > 0:
                        ready, _ = wait_for_ai_service_ready(base_url, budget_seconds=time_left, retry_interval=retry_interval)
                        if ready:
                            continue  # Microservice is ready, retry the prediction immediately!
                    break
                elif isinstance(data, dict):
                    # Validate JSON structure
                    if "prediction" in data or "result" in data:
                        logger.info(f"[AI HTTP] Disease prediction success from {base_url} (attempt {attempts}): {data.get('result')}")
                        return True, data, None
                    else:
                        return False, None, "Invalid prediction response format: missing prediction/result fields"
                else:
                    return False, None, "Invalid JSON data structure received from AI Service"

            # Non-retryable client errors (Bad Request, Unauthorized, Forbidden, Not Found)
            if response.status_code in (400, 401, 403, 404):
                err_msg = f"AI Service returned HTTP {response.status_code}: {response.text[:200]}"
                logger.error(f"[AI HTTP Client Error] {err_msg} (aborting without retry)")
                return False, None, err_msg

            # Transient server / cold start errors (502 Bad Gateway, 503 Service Unavailable, 504 Gateway Timeout)
            if response.status_code in (502, 503, 504):
                logger.warning(
                    f"[AI Cold Start] AI Service returned HTTP {response.status_code} "
                    f"(attempt {attempts}). Container is waking up. Polling /health..."
                )
                time_left = deadline - time.monotonic()
                if time_left > 0:
                    ready, _ = wait_for_ai_service_ready(base_url, budget_seconds=time_left, retry_interval=retry_interval)
                    if ready:
                        continue  # Microservice is ready, retry the prediction immediately!
                break

            # Other 5xx errors (e.g. 500 internal server error with JSON payload)
            if response.status_code == 500:
                err_msg = f"AI Service returned HTTP 500: {response.text[:200]}"
                logger.error(f"[AI HTTP Error] {err_msg}")
                return False, None, err_msg

            # Unhandled status code
            err_msg = f"AI Service returned unexpected HTTP {response.status_code}: {response.text[:200]}"
            logger.error(f"[AI HTTP Error] {err_msg}")
            return False, None, err_msg

        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as req_err:
            logger.warning(
                f"[AI Cold Start] Connection/Timeout error on attempt {attempts}: {req_err}. "
                f"Container may be waking up. Polling /health..."
            )
            time_left = deadline - time.monotonic()
            if time_left > 0:
                ready, _ = wait_for_ai_service_ready(base_url, budget_seconds=time_left, retry_interval=retry_interval)
                if ready:
                    continue  # Microservice is ready, retry prediction!
            break

        except requests.exceptions.RequestException as req_err:
            err_msg = f"AI Service connection error: {str(req_err)}"
            logger.error(f"[AI HTTP Error] {err_msg}")
            return False, None, err_msg

    elapsed = time.monotonic() - start_time
    timeout_msg = f"AI Service timeout ({budget:.0f}s) connecting to {base_url}. Service may be waking from cold sleep."
    logger.warning(f"[AI HTTP Timeout] {timeout_msg} (elapsed: {elapsed:.1f}s)")
    return False, None, timeout_msg


def call_predict_water_http(base_url, avg_temp, avg_hum, avg_soil, timeout=None):
    """
    Calls the HTTP endpoint /predict/water with a strict short, non-blocking timeout.
    NEVER triggers Cold Start retries, NEVER polls /health, and NEVER wakes SnapDeploy.
    If the microservice is sleeping (502/503/504/HTML) or unreachable, fails fast so
    the Optimization view can immediately fall back to the local heuristic formula.
    """
    url = f"{base_url}/predict/water"
    req_timeout = float(timeout) if timeout is not None else 2.0
    req_timeout = max(0.5, min(req_timeout, 5.0))

    try:
        payload = {
            "avg_temperature": float(avg_temp),
            "avg_humidity": float(avg_hum),
            "avg_soil_moisture": float(avg_soil)
        }
        response = requests.post(url, json=payload, timeout=req_timeout)

        if response.status_code == 200:
            data, parse_err = _safe_parse_json(response)
            if parse_err:
                logger.warning(f"[AI HTTP Water] 200 OK received but {parse_err}. Falling back to local heuristic.")
                return False, None, parse_err
            if isinstance(data, dict) and "predicted_water_liters" in data:
                liters = float(data.get("predicted_water_liters", 0.0))
                logger.info(f"[AI HTTP] Water prediction from {base_url}: {liters} L")
                return True, liters, None
            return False, None, "Invalid water prediction response: missing predicted_water_liters"

        if response.status_code in (502, 503, 504):
            err_msg = f"AI Service water endpoint returned HTTP {response.status_code} (service sleeping/unavailable)"
            logger.info(f"[AI HTTP Water] {err_msg} — using local heuristic without waiting.")
            return False, None, err_msg

        err_msg = f"AI Service water endpoint returned HTTP {response.status_code}"
        logger.warning(f"[AI HTTP Water Warning] {err_msg}")
        return False, None, err_msg

    except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as req_err:
        err_msg = f"Water prediction fast-fallback (AI unreachable): {req_err}"
        logger.info(f"[AI HTTP Water] {err_msg}")
        return False, None, err_msg

    except Exception as e:
        logger.warning(f"[AI HTTP Water Warning] Failed calling {base_url}: {e}")
        return False, None, str(e)


# =========================================================
# 2. NATIVE gRPC CLIENT (FALLBACK / LOCAL DEVELOPMENT)
# =========================================================

def get_grpc_target_and_ssl():
    """Parses GRPC_AI_HOST environment variable."""
    raw_host = os.environ.get('GRPC_AI_HOST', 'localhost:50051').strip()
    use_ssl = False

    if raw_host.startswith('https://'):
        raw_host = raw_host[8:]
        use_ssl = True
    elif raw_host.startswith('http://'):
        raw_host = raw_host[7:]
        use_ssl = False

    clean_host = raw_host.split('/')[0].strip()

    ssl_env = os.environ.get('GRPC_AI_USE_SSL', '').strip().lower()
    if ssl_env in ('true', '1', 'yes'):
        use_ssl = True
    elif ssl_env in ('false', '0', 'no'):
        use_ssl = False
    elif ':443' in clean_host:
        use_ssl = True
    elif not clean_host.startswith('localhost') and not clean_host.startswith('127.0.0.1'):
        if ':' not in clean_host:
            clean_host = f"{clean_host}:443"
            use_ssl = True

    return clean_host, use_ssl


def get_grpc_channel(timeout_sec=5):
    """Creates a secure or insecure gRPC channel."""
    target, use_ssl = get_grpc_target_and_ssl()
    options = [
        ('grpc.max_receive_message_length', 50 * 1024 * 1024),
        ('grpc.max_send_message_length', 50 * 1024 * 1024),
        ('grpc.enable_retries', 1),
    ]

    if use_ssl:
        credentials = grpc.ssl_channel_credentials()
        return grpc.secure_channel(target, credentials, options=options)
    else:
        return grpc.insecure_channel(target, options=options)


def call_predict_disease_grpc(image_bytes, timeout=10):
    """Calls the PredictDisease RPC method."""
    target, use_ssl = get_grpc_target_and_ssl()
    try:
        with get_grpc_channel() as channel:
            stub = plant_pb2_grpc.PlantServiceStub(channel)
            request = plant_pb2.PlantRequest(image=image_bytes)
            response = stub.PredictDisease(request, timeout=timeout)

            confidence_percent = int(response.confidence * 100)
            data = {
                "prediction": response.prediction,
                "result": f"{response.prediction} ({confidence_percent}%)",
                "confidence": response.confidence,
                "confidence_percent": confidence_percent,
                "disease_type": response.disease_type,
                "treatment": response.treatment,
            }
            logger.info(f"[gRPC] Success from {target}: {data['result']}")
            return True, data, None

    except grpc.RpcError as rpc_err:
        code = rpc_err.code()
        details = rpc_err.details()
        err_msg = f"gRPC RpcError [{code}]: {details} (target={target}, ssl={use_ssl})"
        logger.error(f"[gRPC Error] {err_msg}")
        return False, None, err_msg

    except Exception as e:
        err_msg = f"Unexpected gRPC error: {str(e)} (target={target}, ssl={use_ssl})"
        logger.error(f"[gRPC Error] {err_msg}")
        return False, None, err_msg


def call_predict_water_grpc(avg_temp, avg_hum, avg_soil, timeout=5):
    """Calls the PredictWaterNeed RPC method."""
    target, use_ssl = get_grpc_target_and_ssl()
    try:
        with get_grpc_channel() as channel:
            stub = plant_pb2_grpc.PlantServiceStub(channel)
            request = plant_pb2.WaterRequest(
                avg_temperature=avg_temp,
                avg_humidity=avg_hum,
                avg_soil_moisture=avg_soil
            )
            response = stub.PredictWaterNeed(request, timeout=timeout)
            logger.info(f"[gRPC] Water prediction from {target}: {response.predicted_water_liters} L")
            return True, response.predicted_water_liters, None

    except Exception as e:
        logger.warning(f"[gRPC Water Warning] Failed calling {target}: {e}")
        return False, None, str(e)


# =========================================================
# 3. PUBLIC INTERFACES (PRESERVED FOR DJANGO VIEWS)
# =========================================================

def call_predict_disease(image_bytes, timeout=None):
    """
    Main disease prediction function called by Django views.
    Routes to HTTP REST API if AI_SERVICE_URL is set, otherwise falls back to gRPC.
    Uses AI_INFERENCE_TIMEOUT (default 30s) or caller's timeout for inference execution.
    """
    ai_url = get_ai_service_url()
    if ai_url:
        return call_predict_disease_http(ai_url, image_bytes, timeout=timeout)
    else:
        grpc_timeout = float(timeout) if timeout is not None else get_inference_timeout()
        return call_predict_disease_grpc(image_bytes, timeout=grpc_timeout)


def call_predict_water(avg_temp, avg_hum, avg_soil, timeout=None):
    """
    Main water prediction function called by Django views.
    Routes to HTTP REST API if AI_SERVICE_URL is set, otherwise falls back to gRPC.
    Strictly non-blocking (default 2.0s timeout, never uses AI_COLD_START_TIMEOUT).
    """
    effective_timeout = float(timeout) if timeout is not None else 2.0
    ai_url = get_ai_service_url()
    if ai_url:
        return call_predict_water_http(ai_url, avg_temp, avg_hum, avg_soil, timeout=effective_timeout)
    else:
        grpc_timeout = min(effective_timeout, 5.0)
        return call_predict_water_grpc(avg_temp, avg_hum, avg_soil, timeout=grpc_timeout)

