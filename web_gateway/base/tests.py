from django.test import TestCase, Client, override_settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.conf import settings
import tempfile
import shutil
from .models import Profile, History, SensorData
from .grpc_client import (
    get_grpc_target_and_ssl,
    get_ai_service_url,
    get_ai_wake_url,
    get_cold_start_timeout,
    get_inference_timeout,
    resolve_cold_start_budget,
    check_ai_service_health,
    wait_for_ai_service_ready,
    wake_ai_service,
    call_predict_disease,
    call_predict_water,
    call_predict_disease_http,
    call_predict_water_http
)
from unittest.mock import patch, MagicMock
import os
import requests


class ConfigurationPriorityTests(TestCase):
    def test_env_timeout_precedence_over_passed_argument(self):
        """
        Verifies that AI_COLD_START_TIMEOUT in os.environ takes strict precedence
        over any default or passed timeout argument (resolves the 90s vs 120s bug).
        """
        os.environ['AI_COLD_START_TIMEOUT'] = '120'
        # Even if a caller passes timeout=90, the env variable 120 must prevail!
        budget = resolve_cold_start_budget(timeout=90)
        self.assertEqual(budget, 120.0)

        # Test custom value
        os.environ['AI_COLD_START_TIMEOUT'] = '150'
        self.assertEqual(resolve_cold_start_budget(timeout=90), 150.0)
        self.assertEqual(get_cold_start_timeout(), 150.0)

        del os.environ['AI_COLD_START_TIMEOUT']

    def test_passed_timeout_used_when_env_unset(self):
        """When AI_COLD_START_TIMEOUT is unset, caller's explicit timeout is respected."""
        if 'AI_COLD_START_TIMEOUT' in os.environ:
            del os.environ['AI_COLD_START_TIMEOUT']

        self.assertEqual(resolve_cold_start_budget(timeout=45), 45.0)
        self.assertEqual(resolve_cold_start_budget(), 120.0)  # default

    def test_inference_timeout_configuration(self):
        """Verifies configurable inference timeout."""
        if 'AI_INFERENCE_TIMEOUT' in os.environ:
            del os.environ['AI_INFERENCE_TIMEOUT']
        self.assertEqual(get_inference_timeout(), 30.0)

        os.environ['AI_INFERENCE_TIMEOUT'] = '45'
        self.assertEqual(get_inference_timeout(), 45.0)
        del os.environ['AI_INFERENCE_TIMEOUT']


class AIClientRoutingTests(TestCase):
    def test_ai_service_url_normalization(self):
        if 'AI_SERVICE_URL' in os.environ:
            del os.environ['AI_SERVICE_URL']
        self.assertIsNone(get_ai_service_url())

        os.environ['AI_SERVICE_URL'] = 'smartcrop-ai.onrender.com'
        self.assertEqual(get_ai_service_url(), 'https://smartcrop-ai.onrender.com')

        os.environ['AI_SERVICE_URL'] = 'https://smartcrop-ai.onrender.com/'
        self.assertEqual(get_ai_service_url(), 'https://smartcrop-ai.onrender.com')

        del os.environ['AI_SERVICE_URL']

    @patch('requests.post')
    def test_http_disease_prediction_immediate_success(self, mock_post):
        """1. Immediate success without cold start."""
        os.environ['AI_SERVICE_URL'] = 'https://smartcrop-ai.onrender.com'
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"content-type": "application/json"}
        mock_resp.text = '{"prediction": "Tomato___Early_blight"}'
        mock_resp.json.return_value = {
            "prediction": "Tomato___Early_blight",
            "confidence": 0.94,
            "confidence_percent": 94,
            "result": "Tomato___Early_blight (94%)",
            "disease_type": "Fungal Disease",
            "treatment": "Apply copper-based fungicide."
        }
        mock_post.return_value = mock_resp

        success, data, err = call_predict_disease(b'fake_image_bytes')
        self.assertTrue(success)
        self.assertIsNone(err)
        self.assertEqual(data["prediction"], "Tomato___Early_blight")
        self.assertEqual(data["confidence_percent"], 94)

        del os.environ['AI_SERVICE_URL']

    @patch('time.sleep')
    @patch('requests.get')
    @patch('requests.post')
    def test_http_disease_prediction_503_retry_and_success(self, mock_post, mock_get, mock_sleep):
        """2. HTTP 503 response followed by successful wake-up & prediction."""
        os.environ['AI_SERVICE_URL'] = 'https://smartcrop-ai.onrender.com'

        resp_503 = MagicMock()
        resp_503.status_code = 503
        resp_503.headers = {"content-type": "text/html"}
        resp_503.text = "<html><body>503 Service Unavailable - Container waking up</body></html>"

        resp_200 = MagicMock()
        resp_200.status_code = 200
        resp_200.headers = {"content-type": "application/json"}
        resp_200.text = '{"prediction": "Potato___Late_blight"}'
        resp_200.json.return_value = {
            "prediction": "Potato___Late_blight",
            "confidence": 0.88,
            "confidence_percent": 88,
            "result": "Potato___Late_blight (88%)",
            "disease_type": "Fungal Disease",
            "treatment": "Apply fungicide immediately."
        }
        mock_post.side_effect = [resp_503, resp_200]

        health_resp = MagicMock()
        health_resp.status_code = 200
        health_resp.headers = {"content-type": "application/json"}
        health_resp.text = '{"status": "healthy", "model_loaded": true}'
        health_resp.json.return_value = {"status": "healthy", "model_loaded": True}
        mock_get.return_value = health_resp

        success, data, err = call_predict_disease(b'fake_image_bytes', timeout=30)
        self.assertTrue(success)
        self.assertIsNone(err)
        self.assertEqual(data["prediction"], "Potato___Late_blight")
        self.assertEqual(mock_post.call_count, 2)
        self.assertTrue(mock_get.called)

        del os.environ['AI_SERVICE_URL']

    @patch('time.sleep')
    @patch('requests.get')
    @patch('requests.post')
    def test_http_disease_prediction_temporary_502_504(self, mock_post, mock_get, mock_sleep):
        """3. Temporary HTTP 502 / 504 errors recovered during cold start."""
        os.environ['AI_SERVICE_URL'] = 'https://smartcrop-ai.onrender.com'

        resp_502 = MagicMock()
        resp_502.status_code = 502
        resp_502.headers = {"content-type": "text/html"}
        resp_502.text = "<html><body>502 Bad Gateway</body></html>"

        resp_200 = MagicMock()
        resp_200.status_code = 200
        resp_200.headers = {"content-type": "application/json"}
        resp_200.text = '{"prediction": "Apple___healthy"}'
        resp_200.json.return_value = {
            "prediction": "Apple___healthy",
            "confidence": 0.99,
            "confidence_percent": 99,
            "result": "Apple___healthy (99%)",
            "disease_type": "Healthy Crop",
            "treatment": "None needed."
        }
        mock_post.side_effect = [resp_502, resp_200]

        h_504 = MagicMock()
        h_504.status_code = 504
        h_504.headers = {"content-type": "text/html"}
        h_504.text = "<html><body>504 Gateway Timeout</body></html>"

        h_200 = MagicMock()
        h_200.status_code = 200
        h_200.headers = {"content-type": "application/json"}
        h_200.text = '{"status": "healthy", "model_loaded": true}'
        h_200.json.return_value = {"status": "healthy", "model_loaded": True}
        mock_get.side_effect = [h_504, h_200]

        success, data, err = call_predict_disease(b'fake_image_bytes', timeout=30)
        self.assertTrue(success)
        self.assertEqual(data["prediction"], "Apple___healthy")

        del os.environ['AI_SERVICE_URL']

    @patch('time.sleep')
    @patch('requests.get')
    @patch('requests.post')
    def test_http_disease_prediction_timeout_budget_exceeded(self, mock_post, mock_get, mock_sleep):
        """4. Timeout budget exceeded when container fails to wake up."""
        os.environ['AI_SERVICE_URL'] = 'https://smartcrop-ai.onrender.com'

        resp_503 = MagicMock()
        resp_503.status_code = 503
        resp_503.headers = {"content-type": "text/html"}
        resp_503.text = "<html><body>Waking up</body></html>"
        mock_post.return_value = resp_503

        h_503 = MagicMock()
        h_503.status_code = 503
        h_503.headers = {"content-type": "text/html"}
        h_503.text = "<html><body>Waking up</body></html>"
        mock_get.return_value = h_503

        time_values = [0.0, 5.0, 10.0, 15.0, 20.0, 25.0, 35.0, 40.0]
        with patch('time.monotonic', side_effect=time_values):
            success, data, err = call_predict_disease(b'fake_image_bytes', timeout=20)

        self.assertFalse(success)
        self.assertIsNone(data)
        self.assertIn("timeout", err.lower())

        del os.environ['AI_SERVICE_URL']

    @patch('requests.post')
    def test_http_disease_prediction_400_no_retry(self, mock_post):
        """5. HTTP 400 client error aborts immediately without retry."""
        os.environ['AI_SERVICE_URL'] = 'https://smartcrop-ai.onrender.com'
        mock_resp = MagicMock()
        mock_resp.status_code = 400
        mock_resp.headers = {"content-type": "application/json"}
        mock_resp.text = '{"error": "No image data received"}'
        mock_post.return_value = mock_resp

        success, data, err = call_predict_disease(b'bad_bytes')
        self.assertFalse(success)
        self.assertIsNone(data)
        self.assertIn("HTTP 400", err)
        self.assertEqual(mock_post.call_count, 1)

        del os.environ['AI_SERVICE_URL']

    @patch('time.sleep')
    @patch('requests.get')
    @patch('requests.post')
    def test_http_disease_prediction_unexpected_html_handled(self, mock_post, mock_get, mock_sleep):
        """6. Unexpected HTML response is rejected safely without crashing."""
        os.environ['AI_SERVICE_URL'] = 'https://smartcrop-ai.onrender.com'

        html_resp = MagicMock()
        html_resp.status_code = 200
        html_resp.headers = {"content-type": "text/html"}
        html_resp.text = "<html><head><title>SnapDeploy</title></head><body>Loading...</body></html>"

        json_resp = MagicMock()
        json_resp.status_code = 200
        json_resp.headers = {"content-type": "application/json"}
        json_resp.text = '{"prediction": "Corn___healthy"}'
        json_resp.json.return_value = {
            "prediction": "Corn___healthy",
            "confidence": 0.95,
            "confidence_percent": 95,
            "result": "Corn___healthy (95%)",
            "disease_type": "Healthy Crop",
            "treatment": "None."
        }
        mock_post.side_effect = [html_resp, json_resp]

        health_resp = MagicMock()
        health_resp.status_code = 200
        health_resp.headers = {"content-type": "application/json"}
        health_resp.text = '{"status": "healthy", "model_loaded": true}'
        health_resp.json.return_value = {"status": "healthy", "model_loaded": True}
        mock_get.return_value = health_resp

        success, data, err = call_predict_disease(b'fake_bytes', timeout=25)
        self.assertTrue(success)
        self.assertEqual(data["prediction"], "Corn___healthy")

        del os.environ['AI_SERVICE_URL']

    @patch('requests.get')
    def test_check_ai_service_health_snapdeploy_waking_screen(self, mock_get):
        """SnapDeploy 'Container is Sleeping — Starting up...' page recognized as waking_up."""
        html_resp = MagicMock()
        html_resp.status_code = 503
        html_resp.headers = {"content-type": "text/html; charset=utf-8"}
        html_resp.text = """
        <!DOCTYPE html>
        <html><head><title>Container is Sleeping</title></head>
        <body>
            <h1>Container is Sleeping</h1>
            <p>Starting up... (5s)</p>
        </body></html>
        """
        mock_get.return_value = html_resp

        is_healthy, state, data, msg, needs_wake = check_ai_service_health("https://smartcrop-ai.example.com")
        self.assertFalse(is_healthy)
        self.assertEqual(state, "waking_up")
        self.assertIn("waking up", msg.lower())
        self.assertTrue(needs_wake)

    @patch('requests.post')
    def test_http_water_prediction_success(self, mock_post):
        os.environ['AI_SERVICE_URL'] = 'https://smartcrop-ai.onrender.com'
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"content-type": "application/json"}
        mock_resp.json.return_value = {
            "predicted_water_liters": 3.75
        }
        mock_post.return_value = mock_resp

        success, liters, err = call_predict_water(28.0, 50.0, 35.0)
        self.assertTrue(success)
        self.assertIsNone(err)
        self.assertEqual(liters, 3.75)

        del os.environ['AI_SERVICE_URL']


class AIStatusEndpointTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='statusfarmer', password='password123')
        self.client = Client()

    def test_ai_status_requires_authentication(self):
        """GET /api/ai/status/ requires authentication (redirects anonymous users)."""
        response = self.client.get('/api/ai/status/')
        self.assertEqual(response.status_code, 302)

    @patch('base.views.check_ai_service_health')
    @patch('base.views.get_ai_service_url')
    def test_ai_status_ready_response(self, mock_url, mock_health):
        """Returns ready state with no-cache headers when service is healthy."""
        self.client.login(username='statusfarmer', password='password123')
        mock_url.return_value = 'https://smartcrop-ai.onrender.com'
        mock_health.return_value = (
            True,
            "ready",
            {"status": "healthy", "model_loaded": True, "device": "cpu"},
            "AI microservice is ready and model is loaded",
            False
        )

        response = self.client.get('/api/ai/status/')
        self.assertEqual(response.status_code, 200)
        json_data = response.json()
        self.assertEqual(json_data["status"], "ready")
        self.assertTrue(json_data["model_loaded"])
        self.assertEqual(json_data["device"], "cpu")

        # Verify no-cache headers
        self.assertIn("no-cache", response.headers.get("Cache-Control", ""))
        self.assertIn("no-store", response.headers.get("Cache-Control", ""))

    @patch('base.views.check_ai_service_health')
    @patch('base.views.get_ai_service_url')
    def test_ai_status_waking_up_response(self, mock_url, mock_health):
        """Returns waking_up state when container is sleeping/booting."""
        self.client.login(username='statusfarmer', password='password123')
        mock_url.return_value = 'https://smartcrop-ai.onrender.com'
        mock_health.return_value = (
            False,
            "waking_up",
            None,
            "AI microservice is waking up (HTTP 503)",
            True
        )

        response = self.client.get('/api/ai/status/')
        self.assertEqual(response.status_code, 200)
        json_data = response.json()
        self.assertEqual(json_data["status"], "waking_up")
        self.assertFalse(json_data["model_loaded"])

    @patch('base.views.check_ai_service_health')
    @patch('base.views.get_ai_service_url')
    def test_ai_status_does_not_loop_or_sleep(self, mock_url, mock_health):
        """Ensures the endpoint performs a single, non-blocking check."""
        self.client.login(username='statusfarmer', password='password123')
        mock_url.return_value = 'https://smartcrop-ai.onrender.com'
        mock_health.return_value = (False, "waking_up", None, "Waking", True)

        response = self.client.get('/api/ai/status/')
        self.assertEqual(response.status_code, 200)
        # check_ai_service_health must be called exactly once
        self.assertEqual(mock_health.call_count, 1)

    @patch('base.views.get_ai_service_url')
    def test_ai_status_grpc_fallback_mode(self, mock_url):
        """When AI_SERVICE_URL is unset, status returns ready (local gRPC mode)."""
        self.client.login(username='statusfarmer', password='password123')
        mock_url.return_value = None

        response = self.client.get('/api/ai/status/')
        self.assertEqual(response.status_code, 200)
        json_data = response.json()
        self.assertEqual(json_data["status"], "ready")
        self.assertEqual(json_data["mode"], "grpc")


class GRPCClientConfigTests(TestCase):
    def test_grpc_target_cleaning(self):
        if 'GRPC_AI_HOST' in os.environ:
            del os.environ['GRPC_AI_HOST']
        target, ssl = get_grpc_target_and_ssl()
        self.assertEqual(target, 'localhost:50051')
        self.assertFalse(ssl)

        os.environ['GRPC_AI_HOST'] = 'https://smartcrop-ai.onrender.com'
        target, ssl = get_grpc_target_and_ssl()
        self.assertEqual(target, 'smartcrop-ai.onrender.com:443')
        self.assertTrue(ssl)

        os.environ['GRPC_AI_HOST'] = 'http://127.0.0.1:50051'
        target, ssl = get_grpc_target_and_ssl()
        self.assertEqual(target, '127.0.0.1:50051')
        self.assertFalse(ssl)

        if 'GRPC_AI_HOST' in os.environ:
            del os.environ['GRPC_AI_HOST']

    @patch('base.grpc_client.call_predict_disease_grpc')
    def test_local_grpc_mode_routing_preserved(self, mock_grpc):
        """Local gRPC mode is used when AI_SERVICE_URL is unset."""
        if 'AI_SERVICE_URL' in os.environ:
            del os.environ['AI_SERVICE_URL']

        mock_grpc.return_value = (True, {"result": "Tomato___healthy (99%)"}, None)
        success, data, err = call_predict_disease(b'test_image_bytes')
        self.assertTrue(success)
        mock_grpc.assert_called_once()


class ViewPredictionAndHistoryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='testfarmer', password='password123')
        self.client = Client()
        self.client.login(username='testfarmer', password='password123')

    @patch('base.views.call_predict_disease')
    def test_view_analyze_failure_does_not_save_history(self, mock_predict):
        """No history creation when AI diagnosis fails."""
        mock_predict.return_value = (False, None, "AI Service cold start timeout (90s)")

        from io import BytesIO
        from PIL import Image
        buf = BytesIO()
        Image.new('RGB', (1, 1), color='green').save(buf, format='PNG')
        uploaded_image = SimpleUploadedFile("failed_leaf.png", buf.getvalue(), content_type="image/png")

        initial_count = History.objects.count()
        response = self.client.post('/analyze/', {'image': uploaded_image})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(History.objects.count(), initial_count)
        self.assertIn('image_url', response.context)
        self.assertIsNotNone(response.context['image_url'])
        self.assertFalse(response.context['is_success'])
        self.assertIsNone(response.context['result'])

    @patch('base.views.call_predict_disease')
    def test_view_analyze_success_saves_history(self, mock_predict):
        """Successful AI prediction is correctly saved to history."""
        mock_predict.return_value = (
            True,
            {
                "result": "Tomato___healthy (98%)",
                "prediction": "Tomato___healthy",
                "disease_type": "Healthy Crop",
                "treatment": "Maintain regular watering schedule."
            },
            None
        )

        from io import BytesIO
        from PIL import Image
        buf = BytesIO()
        Image.new('RGB', (1, 1), color='green').save(buf, format='PNG')
        uploaded_image = SimpleUploadedFile("healthy_leaf.png", buf.getvalue(), content_type="image/png")

        initial_count = History.objects.count()
        response = self.client.post('/analyze/', {'image': uploaded_image})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(History.objects.count(), initial_count + 1)
        self.assertTrue(response.context['is_success'])
        self.assertEqual(response.context['result'], "Tomato___healthy (98%)")

    def test_optimization_formula_fallback(self):
        SensorData.objects.create(
            device_id="node_01",
            temperature=28.0,
            humidity=60.0,
            soil_moisture=45.0
        )
        response = self.client.get('/optimization/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('predicted_water', response.context)
        self.assertAlmostEqual(response.context['predicted_water'], 3.1, places=1)
        self.assertIn('is_ai_prediction', response.context)


class AIWakeMechanismTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='wakefarmer', password='password123')
        self.client = Client()

    def test_wake_url_environment_variable(self):
        """AI_WAKE_URL is read from environment properly."""
        os.environ['AI_WAKE_URL'] = 'https://snapdeploy.dev/api/public/wake/test-container'
        self.assertEqual(get_ai_wake_url(), 'https://snapdeploy.dev/api/public/wake/test-container')
        del os.environ['AI_WAKE_URL']

    @patch('requests.post')
    def test_wake_ai_service_success(self, mock_post):
        """wake_ai_service sends POST with empty body and handles HTTP 200 STARTING."""
        os.environ['AI_WAKE_URL'] = 'https://snapdeploy.dev/api/public/wake/smartcrop-ai-2290e'
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "status": "STARTING",
            "message": "Container wake initiated"
        }
        mock_post.return_value = mock_resp

        success, status_val, msg = wake_ai_service()
        self.assertTrue(success)
        self.assertEqual(status_val, "STARTING")
        self.assertIn("initiated", msg)

        # Verify POST arguments: URL and application/json header
        mock_post.assert_called_once()
        args, kwargs = mock_post.call_args
        self.assertEqual(args[0], 'https://snapdeploy.dev/api/public/wake/smartcrop-ai-2290e')
        self.assertEqual(kwargs['headers']['Content-Type'], 'application/json')

        del os.environ['AI_WAKE_URL']

    @patch('requests.post')
    def test_wake_ai_service_rate_limited_429(self, mock_post):
        """wake_ai_service handles HTTP 429 rate limit cleanly."""
        os.environ['AI_WAKE_URL'] = 'https://snapdeploy.dev/api/public/wake/smartcrop-ai-2290e'
        mock_resp = MagicMock()
        mock_resp.status_code = 429
        mock_post.return_value = mock_resp

        success, status_val, msg = wake_ai_service()
        self.assertFalse(success)
        self.assertEqual(status_val, "rate_limited")
        self.assertIn("rate limit", msg.lower())

        del os.environ['AI_WAKE_URL']

    @patch('requests.get')
    def test_check_health_detects_x_wake_page_header(self, mock_get):
        """check_ai_service_health identifies X-Wake-Page: true header and returns needs_wake=True."""
        mock_resp = MagicMock()
        mock_resp.status_code = 503
        mock_resp.headers = {
            "content-type": "text/html",
            "x-wake-page": "true"
        }
        mock_resp.text = "<html><body>Container is Sleeping — Starting up...</body></html>"
        mock_get.return_value = mock_resp

        is_healthy, state, data, msg, needs_wake = check_ai_service_health("https://smartcrop-ai.containers.snapdeploy.app")
        self.assertFalse(is_healthy)
        self.assertEqual(state, "waking_up")
        self.assertTrue(needs_wake)

    def test_ai_wake_view_requires_login(self):
        """POST /api/ai/wake/ redirects anonymous users to login."""
        response = self.client.post('/api/ai/wake/')
        self.assertEqual(response.status_code, 302)

    def test_ai_wake_view_requires_post(self):
        """GET /api/ai/wake/ returns HTTP 405 Method Not Allowed."""
        self.client.login(username='wakefarmer', password='password123')
        response = self.client.get('/api/ai/wake/')
        self.assertEqual(response.status_code, 405)

    @patch('base.views.wake_ai_service')
    def test_ai_wake_view_success_and_cache_debounce(self, mock_wake):
        """POST /api/ai/wake/ triggers wake and debounces subsequent requests."""
        from django.core.cache import cache
        cache.clear()

        self.client.login(username='wakefarmer', password='password123')
        mock_wake.return_value = (True, "STARTING", "Container wake initiated")

        # 1st call: triggers wake_ai_service
        response1 = self.client.post('/api/ai/wake/')
        self.assertEqual(response1.status_code, 200)
        json1 = response1.json()
        self.assertTrue(json1["success"])
        self.assertEqual(mock_wake.call_count, 1)

        # 2nd immediate call: blocked by debounce lock
        response2 = self.client.post('/api/ai/wake/')
        self.assertEqual(response2.status_code, 200)
        json2 = response2.json()
        self.assertEqual(json2["status"], "already_waking")
        # wake_ai_service must NOT be called again
        self.assertEqual(mock_wake.call_count, 1)

        cache.clear()




# =============================================================================
# ISOLATED TEST STORAGE SETTINGS (No real media / Cloudinary / static manifest)
# =============================================================================

_TEST_MEDIA_DIR = tempfile.mkdtemp(prefix="smartcrop_test_media_")

TEST_STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}


# =============================================================================
# HISTORY NUMBERING TESTS
# =============================================================================

@override_settings(STORAGES=TEST_STORAGES, MEDIA_ROOT=_TEST_MEDIA_DIR)
class HistoryVisualNumberingTests(TestCase):
    """
    Tests for per-user visual history numbering.
    PostgreSQL primary keys are never modified; user_visual_id is a display-only
    attribute computed on the queryset in the history() view.
    """

    def setUp(self):
        self.userA = User.objects.create_user(username='user_a_num', password='pass123')
        self.userB = User.objects.create_user(username='user_b_num', password='pass123')
        self.client = Client()
        # Minimal valid image bytes
        self._img_bytes = (
            b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01'
            b'\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4'
        )

    def _make_history(self, user, result='Tomato___healthy (99%)', n=1):
        """Create n History records for user and return the list."""
        records = []
        for i in range(n):
            img = SimpleUploadedFile(f"leaf_{i}.png", self._img_bytes, content_type="image/png")
            records.append(History.objects.create(
                user=user,
                image=img,
                result=result,
                disease_type='Healthy',
                treatment='None'
            ))
        return records

    # ------------------------------------------------------------------
    # Visual ID computation helper (mirrors the view logic)
    # ------------------------------------------------------------------
    def _get_visual_ids(self, user):
        """Return list of user_visual_id values in display order (newest first)."""
        from django.core.paginator import Paginator
        items = History.objects.filter(user=user).order_by('-created_at', '-id')
        total = items.count()
        paginator = Paginator(items, 5)
        page = paginator.get_page(1)
        page_start = total - page.start_index() + 1 if total > 0 else 0
        return [page_start - idx for idx, _ in enumerate(page)]

    # ------------------------------------------------------------------

    def test_first_analysis_displays_id_1(self):
        """A user's very first analysis must show visual ID #1."""
        self._make_history(self.userA, n=1)
        ids = self._get_visual_ids(self.userA)
        self.assertEqual(ids, [1])

    def test_second_analysis_displays_id_2(self):
        """Second analysis must show #2, first shows #1 (newest first)."""
        self._make_history(self.userA, n=2)
        ids = self._get_visual_ids(self.userA)
        # Newest first → [2, 1]
        self.assertEqual(ids, [2, 1])

    def test_three_analyses_in_order(self):
        self._make_history(self.userA, n=3)
        ids = self._get_visual_ids(self.userA)
        self.assertEqual(ids, [3, 2, 1])

    def test_independent_numbering_between_users(self):
        """UserA and UserB each start at #1 independently."""
        self._make_history(self.userA, n=3)
        self._make_history(self.userB, n=2)
        ids_a = self._get_visual_ids(self.userA)
        ids_b = self._get_visual_ids(self.userB)
        self.assertEqual(ids_a, [3, 2, 1])
        self.assertEqual(ids_b, [2, 1])

    def test_postgresql_pk_never_modified(self):
        """The real PostgreSQL primary key (id) must remain unchanged."""
        records = self._make_history(self.userA, n=2)
        original_ids = [r.id for r in records]
        # Reload from DB
        for orig_id in original_ids:
            obj = History.objects.get(id=orig_id)
            self.assertEqual(obj.id, orig_id)

    def test_numbering_after_delete_recalculates(self):
        """After deleting one record, visual IDs recalculate correctly."""
        records = self._make_history(self.userA, n=3)
        # Delete the second one (middle) using its real PK
        records[1].delete()
        ids = self._get_visual_ids(self.userA)
        # 2 items remain → newest first → [2, 1]
        self.assertEqual(ids, [2, 1])

    def test_clear_history_only_deletes_own_records(self):
        """clear_all_history must NOT delete other users' records."""
        self._make_history(self.userA, n=2)
        self._make_history(self.userB, n=3)

        self.client.login(username='user_a_num', password='pass123')
        response = self.client.post('/history/clear/')
        self.assertEqual(response.status_code, 302)

        self.assertEqual(History.objects.filter(user=self.userA).count(), 0)
        self.assertEqual(History.objects.filter(user=self.userB).count(), 3)

    def test_after_clear_next_analysis_is_id_1(self):
        """After clearing history, the next analysis shows visual ID #1."""
        self._make_history(self.userA, n=3)
        History.objects.filter(user=self.userA).delete()
        self._make_history(self.userA, n=1)
        ids = self._get_visual_ids(self.userA)
        self.assertEqual(ids, [1])

    def test_delete_history_requires_own_record(self):
        """A user cannot delete a record belonging to another user (404)."""
        records_b = self._make_history(self.userB, n=1)
        self.client.login(username='user_a_num', password='pass123')
        response = self.client.post(f'/history/delete/{records_b[0].id}/')
        # Must return 404, not 200/302
        self.assertEqual(response.status_code, 404)
        # Record must still exist
        self.assertTrue(History.objects.filter(id=records_b[0].id).exists())

    def test_history_view_requires_authentication(self):
        """Unauthenticated users are redirected from /history/."""
        response = self.client.get('/history/')
        self.assertEqual(response.status_code, 302)

    def test_history_view_returns_200_for_authenticated_user(self):
        """Authenticated user can access /history/ and sees ID: #1, #2 in descending order."""
        self._make_history(self.userA, n=2)
        self.client.login(username='user_a_num', password='pass123')
        response = self.client.get('/history/')
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        self.assertIn('ID: #2', html)
        self.assertIn('ID: #1', html)
        # Newest (#2) must appear before oldest (#1)
        self.assertLess(html.index('ID: #2'), html.index('ID: #1'))

    def test_pagination_view_does_not_reset_numbering(self):
        """GET /history/?page=2 renders ID: #2 and ID: #1 without resetting."""
        self._make_history(self.userA, n=7)
        self.client.login(username='user_a_num', password='pass123')
        resp_p1 = self.client.get('/history/?page=1')
        self.assertEqual(resp_p1.status_code, 200)
        html_p1 = resp_p1.content.decode('utf-8')
        self.assertIn('ID: #7', html_p1)
        self.assertIn('ID: #3', html_p1)
        self.assertNotIn('ID: #2', html_p1)

        resp_p2 = self.client.get('/history/?page=2')
        self.assertEqual(resp_p2.status_code, 200)
        html_p2 = resp_p2.content.decode('utf-8')
        self.assertIn('ID: #2', html_p2)
        self.assertIn('ID: #1', html_p2)
        self.assertNotIn('ID: #7', html_p2)

    def test_pagination_does_not_reset_numbering(self):
        """
        On page 2, visual IDs continue from where page 1 left off.
        With 7 items and page size 5:
          Page 1: items 7, 6, 5, 4, 3  (visual IDs 7,6,5,4,3)
          Page 2: items 2, 1           (visual IDs 2,1)
        """
        from django.core.paginator import Paginator
        self._make_history(self.userA, n=7)
        items = History.objects.filter(user=self.userA).order_by('-created_at', '-id')
        total = items.count()
        paginator = Paginator(items, 5)

        page1 = paginator.get_page(1)
        p1_start = total - page1.start_index() + 1
        p1_ids = [p1_start - i for i in range(len(page1.object_list))]
        self.assertEqual(p1_ids, [7, 6, 5, 4, 3])

        page2 = paginator.get_page(2)
        p2_start = total - page2.start_index() + 1
        p2_ids = [p2_start - i for i in range(len(page2.object_list))]
        self.assertEqual(p2_ids, [2, 1])


# =============================================================================
# DASHBOARD IoT DEMO/LIVE MODE TESTS
# =============================================================================

@override_settings(STORAGES=TEST_STORAGES, MEDIA_ROOT=_TEST_MEDIA_DIR)
class IoTDemoLiveModeTests(TestCase):
    """
    Tests for the smart IoT Demo/Live mode in the dashboard.
    Verifies detection logic, demo values, and that simulated data is NEVER
    persisted to SensorData.
    """

    def setUp(self):
        self.user = User.objects.create_user(username='iot_tester', password='pass123')
        self.client = Client()
        self.client.login(username='iot_tester', password='pass123')
        # Clear the IoT cache before each test
        from django.core.cache import cache
        cache.clear()

    def tearDown(self):
        from django.core.cache import cache
        cache.clear()

    def _wokwi_payload(self, temp=26.5, hum=58.0, soil=42.0):
        return {
            "device_id": "node_souss_agri_01",
            "sensors": {
                "soil_moisture_percent": soil,
                "air_temperature_c": temp,
                "air_humidity_percent": hum,
            }
        }

    # ------------------------------------------------------------------
    # get_iot_telemetry_state() unit tests
    # ------------------------------------------------------------------

    def test_no_data_returns_demo_mode(self):
        """When SensorData is empty, telemetry state must be demo mode."""
        from base.views import get_iot_telemetry_state
        SensorData.objects.all().delete()
        is_live, data, last_seen, device_id = get_iot_telemetry_state()
        self.assertFalse(is_live)
        self.assertIsNone(device_id)

    def test_stale_data_returns_demo_mode(self):
        """Data older than IOT_DATA_STALE_TIMEOUT triggers demo mode."""
        from base.views import get_iot_telemetry_state
        from django.utils import timezone as tz
        from datetime import timedelta

        old_time = tz.now() - timedelta(seconds=120)
        # Create record with an old timestamp via update() to bypass auto_now_add
        record = SensorData.objects.create(
            device_id='node_souss_agri_01',
            temperature=22.0,
            humidity=50.0,
            soil_moisture=30.0
        )
        SensorData.objects.filter(pk=record.pk).update(timestamp=old_time)

        is_live, data, last_seen, device_id = get_iot_telemetry_state()
        self.assertFalse(is_live)

    def test_fresh_data_returns_live_mode(self):
        """Data within IOT_DATA_STALE_TIMEOUT triggers live mode."""
        from base.views import get_iot_telemetry_state
        SensorData.objects.create(
            device_id='node_souss_agri_01',
            temperature=26.5,
            humidity=58.0,
            soil_moisture=42.0
        )
        is_live, data, last_seen, device_id = get_iot_telemetry_state()
        self.assertTrue(is_live)
        self.assertEqual(data['temperature'], 26.5)
        self.assertEqual(data['humidity'], 58.0)
        self.assertEqual(data['soil_moisture'], 42.0)

    def test_demo_values_are_correct(self):
        """Demo mode must display exactly 26.5°C / 58.0% / 42.0%."""
        from base.views import get_iot_telemetry_state, IOT_DEMO_VALUES
        SensorData.objects.all().delete()
        is_live, data, _, _ = get_iot_telemetry_state()
        self.assertFalse(is_live)
        self.assertEqual(data['temperature'], IOT_DEMO_VALUES['temperature'])
        self.assertEqual(data['humidity'], IOT_DEMO_VALUES['humidity'])
        self.assertEqual(data['soil_moisture'], IOT_DEMO_VALUES['soil_moisture'])

    def test_real_zero_value_not_treated_as_absent(self):
        """A real sensor reading of 0.0 must not trigger demo mode."""
        from base.views import get_iot_telemetry_state
        SensorData.objects.create(
            device_id='node_souss_agri_01',
            temperature=0.0,
            humidity=0.0,
            soil_moisture=0.0
        )
        is_live, data, _, _ = get_iot_telemetry_state()
        self.assertTrue(is_live)
        self.assertEqual(data['temperature'], 0.0)

    # ------------------------------------------------------------------
    # Heartbeat (repeated identical values must not disconnect device)
    # ------------------------------------------------------------------

    def test_repeated_identical_values_maintain_live_mode(self):
        """
        When Wokwi sends identical values (ignored by deduplication),
        the heartbeat cache keeps the device in Live IoT Mode.
        """
        import json
        from base.views import get_iot_telemetry_state

        payload = json.dumps(self._wokwi_payload())

        # First send: saved to DB
        r1 = self.client.post(
            '/api/iot-data/',
            data=payload,
            content_type='application/json'
        )
        self.assertIn(r1.json()['status'], ['saved', 'ignored'])

        # Second send with same values: DB insertion ignored, but heartbeat updated
        r2 = self.client.post(
            '/api/iot-data/',
            data=payload,
            content_type='application/json'
        )
        self.assertEqual(r2.json()['status'], 'ignored')

        # Device must still be detected as live (heartbeat in cache)
        is_live, data, _, _ = get_iot_telemetry_state()
        self.assertTrue(is_live)

    # ------------------------------------------------------------------
    # Dashboard view context variable tests
    # ------------------------------------------------------------------

    def test_dashboard_context_has_is_live_iot_false_when_no_data(self):
        """Dashboard context must include is_live_iot=False when no data."""
        SensorData.objects.all().delete()
        response = self.client.get('/dashbord/')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context['is_live_iot'])

    def test_dashboard_context_has_is_live_iot_true_with_fresh_data(self):
        """Dashboard context must include is_live_iot=True with fresh sensor data."""
        SensorData.objects.create(
            device_id='node_souss_agri_01',
            temperature=26.5,
            humidity=58.0,
            soil_moisture=42.0
        )
        response = self.client.get('/dashbord/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context['is_live_iot'])

    # ------------------------------------------------------------------
    # /api/iot-status/ endpoint tests
    # ------------------------------------------------------------------

    def test_iot_status_requires_authentication(self):
        """GET /api/iot-status/ redirects anonymous users."""
        self.client.logout()
        response = self.client.get('/api/iot-status/')
        self.assertEqual(response.status_code, 302)

    def test_iot_status_returns_demo_mode_when_no_data(self):
        """GET /api/iot-status/ returns mode=demo when no data exists."""
        SensorData.objects.all().delete()
        response = self.client.get('/api/iot-status/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['mode'], 'demo')
        self.assertFalse(data['is_live'])
        # Verify correct demo values
        self.assertEqual(data['temperature'], 26.5)
        self.assertEqual(data['humidity'], 58.0)
        self.assertEqual(data['soil_moisture'], 42.0)

    def test_iot_status_returns_live_mode_with_fresh_data(self):
        """GET /api/iot-status/ returns mode=live with recent sensor data."""
        SensorData.objects.create(
            device_id='node_souss_agri_01',
            temperature=28.0,
            humidity=55.0,
            soil_moisture=38.0
        )
        response = self.client.get('/api/iot-status/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['mode'], 'live')
        self.assertTrue(data['is_live'])
        self.assertEqual(data['temperature'], 28.0)

    def test_iot_status_has_no_cache_header(self):
        """IoT status endpoint must not be cached."""
        SensorData.objects.all().delete()
        response = self.client.get('/api/iot-status/')
        self.assertIn('no-cache', response.headers.get('Cache-Control', ''))

    # ------------------------------------------------------------------
    # IoT data ingest / Wokwi format preservation
    # ------------------------------------------------------------------

    def test_wokwi_json_format_accepted(self):
        """The original Wokwi JSON format must be accepted without modification."""
        import json
        payload = json.dumps(self._wokwi_payload())
        response = self.client.post(
            '/api/iot-data/',
            data=payload,
            content_type='application/json'
        )
        self.assertIn(response.status_code, [200])
        self.assertIn(response.json()['status'], ['saved', 'ignored'])

    def test_simulated_demo_values_not_saved_to_db(self):
        """
        Demo mode values (26.5/58.0/42.0) must never be inserted into
        SensorData automatically by the dashboard logic.
        """
        from base.views import get_iot_telemetry_state, IOT_DEMO_VALUES
        SensorData.objects.all().delete()

        initial_count = SensorData.objects.count()
        # Call telemetry state (what dashboard does internally)
        get_iot_telemetry_state()
        # Also call dashboard view
        self.client.get('/dashbord/')
        # Also call iot_status
        self.client.get('/api/iot-status/')

        self.assertEqual(SensorData.objects.count(), initial_count,
                         "Demo mode must not insert simulated values into SensorData")

    def test_iot_polling_does_not_wake_ai_service(self):
        """
        IoT status polling endpoint must NOT call AI health check
        or wake endpoint. It only checks IoT connectivity.
        """
        with patch('base.views.check_ai_service_health') as mock_health, \
             patch('base.views.wake_ai_service') as mock_wake:
            SensorData.objects.all().delete()
            self.client.get('/api/iot-status/')
            mock_health.assert_not_called()
            mock_wake.assert_not_called()

    def test_dashboard_notification_hides_on_reconnect_and_returns_on_disconnect(self):
        """
        Dashboard shows Demo Mode banner when disconnected, hides it (d-none)
        when Wokwi reconnects, and shows it again if data expires.
        """
        from django.utils import timezone as tz
        from datetime import timedelta

        # 1. No data -> Demo Mode banner visible, Demo Value badges
        SensorData.objects.all().delete()
        resp_demo = self.client.get('/dashbord/')
        html_demo = resp_demo.content.decode('utf-8')
        self.assertIn('IoT Device Disconnected — Demo Mode Active', html_demo)
        self.assertIn('Demo Value', html_demo)
        self.assertIn('26.5', html_demo)
        self.assertIn('58.0', html_demo)
        self.assertIn('42.0', html_demo)

        # 2. Reconnect with fresh data -> banner hidden (d-none), Live Data & IoT Device Connected
        rec = SensorData.objects.create(
            device_id='node_souss_agri_01',
            temperature=29.4,
            humidity=61.2,
            soil_moisture=35.0
        )
        resp_live = self.client.get('/dashbord/')
        html_live = resp_live.content.decode('utf-8')
        self.assertIn('id="demoModeBanner"', html_live)
        self.assertIn('d-none', html_live.split('id="demoModeBanner"')[1].split('>')[0])
        self.assertIn('Live Data', html_live)
        self.assertIn('IoT Device Connected', html_live)
        self.assertIn('29.4', html_live)

        # 3. Disconnect (stale timestamp) -> back to Demo Mode
        SensorData.objects.filter(pk=rec.pk).update(timestamp=tz.now() - timedelta(seconds=120))
        resp_back_demo = self.client.get('/dashbord/')
        html_back_demo = resp_back_demo.content.decode('utf-8')
        self.assertNotIn('d-none', html_back_demo.split('id="demoModeBanner"')[1].split('>')[0])
        self.assertIn('Demo Value', html_back_demo)

    def test_iot_stale_timeout_env_var(self):
        """IOT_DATA_STALE_TIMEOUT environment variable configures staleness threshold."""
        from base.views import get_iot_stale_timeout
        os.environ['IOT_DATA_STALE_TIMEOUT'] = '45'
        try:
            self.assertEqual(get_iot_stale_timeout(), 45.0)
        finally:
            del os.environ['IOT_DATA_STALE_TIMEOUT']


# =============================================================================
# NON-REGRESSION TESTS (verify previously working features still work)
# =============================================================================

@override_settings(STORAGES=TEST_STORAGES, MEDIA_ROOT=_TEST_MEDIA_DIR)
class NonRegressionTests(TestCase):
    """
    Smoke tests to ensure previously working features were not broken
    during the history numbering and IoT Demo/Live mode changes.
    """

    def setUp(self):
        self.user = User.objects.create_user(username='regression_user', password='pass123')
        self.client = Client()
        self.client.login(username='regression_user', password='pass123')

    def test_home_page_accessible(self):
        self.client.logout()
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)

    def test_login_page_accessible(self):
        self.client.logout()
        response = self.client.get('/login/')
        self.assertEqual(response.status_code, 200)

    def test_dashboard_accessible_authenticated(self):
        response = self.client.get('/dashbord/')
        self.assertEqual(response.status_code, 200)

    def test_history_accessible_authenticated(self):
        response = self.client.get('/history/')
        self.assertEqual(response.status_code, 200)

    def test_analyze_page_accessible_authenticated(self):
        response = self.client.get('/analyze/')
        self.assertEqual(response.status_code, 200)

    def test_ai_status_still_works(self):
        """GET /api/ai/status/ still returns valid JSON."""
        with patch('base.views.get_ai_service_url') as mock_url, \
             patch('base.views.check_ai_service_health') as mock_health:
            mock_url.return_value = None  # local gRPC mode
            response = self.client.get('/api/ai/status/')
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual(data['status'], 'ready')

    @patch('base.views.call_predict_disease')
    def test_failed_prediction_not_saved_to_history(self, mock_predict):
        """Regression: failed AI prediction must not create a History record."""
        mock_predict.return_value = (False, None, "Service unavailable")
        from io import BytesIO
        from PIL import Image
        buf = BytesIO()
        Image.new('RGB', (1, 1), color='green').save(buf, format='PNG')
        img = SimpleUploadedFile("leaf.png", buf.getvalue(), content_type="image/png")
        initial_count = History.objects.filter(user=self.user).count()
        response = self.client.post('/analyze/', {'image': img})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(History.objects.filter(user=self.user).count(), initial_count)

    def test_clear_history_does_not_affect_other_users(self):
        """Regression: clear_all_history only clears own records."""
        other_user = User.objects.create_user(username='other_reg', password='pass123')
        img_bytes = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01'
                     b'\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4')
        History.objects.create(
            user=other_user,
            image=SimpleUploadedFile("other.png", img_bytes, content_type="image/png"),
            result='Healthy',
            disease_type='OK',
            treatment='None'
        )
        self.client.post('/history/clear/')
        self.assertEqual(History.objects.filter(user=other_user).count(), 1)

    def test_iot_data_ingest_endpoint_preserved(self):
        """Regression: Wokwi ingest endpoint still accepts data at /api/iot-data/."""
        import json
        payload = json.dumps({
            "device_id": "node_souss_agri_01",
            "sensors": {
                "soil_moisture_percent": 42.0,
                "air_temperature_c": 26.5,
                "air_humidity_percent": 58.0,
            }
        })
        response = self.client.post(
            '/api/iot-data/',
            data=payload,
            content_type='application/json'
        )
        self.assertIn(response.status_code, [200])
        self.assertIn(response.json()['status'], ['saved', 'ignored'])

    def test_signup_creates_new_user_account(self):
        """Regression: /signup/ creates a new user and redirects to login."""
        self.client.logout()
        response = self.client.post('/signup/', {
            'username': 'new_reg_farmer',
            'last_name': 'Farmer',
            'email': 'farmer@example.com',
            'pay': 'Morocco',
            'ville': 'Agadir',
            'password1': 'StrongPass123!',
            'password2': 'StrongPass123!',
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.filter(username='new_reg_farmer').exists())


# =============================================================================
# OPTIMIZATION PERFORMANCE & NO-COLD-START TESTS
# =============================================================================

@override_settings(STORAGES=TEST_STORAGES, MEDIA_ROOT=_TEST_MEDIA_DIR)
class OptimizationFastFallbackTests(TestCase):
    """
    Verifies that /optimization/ renders immediately with the local heuristic,
    never triggers SnapDeploy Cold Start loops, and that call_predict_water_http
    fails fast on 503/timeout/connection errors.
    """

    def setUp(self):
        self.user = User.objects.create_user(username='opt_farmer', password='pass123')
        self.client = Client()
        self.client.login(username='opt_farmer', password='pass123')

    def test_optimization_default_renders_fast_without_calling_ai(self):
        """By default, /optimization/ uses local heuristic and never calls call_predict_water."""
        import time
        os.environ.pop('OPTIMIZATION_USE_REMOTE_AI', None)
        SensorData.objects.create(
            device_id="node_souss_agri_01",
            temperature=26.5,
            humidity=58.0,
            soil_moisture=42.0,
        )
        with patch('base.views.call_predict_water') as mock_water:
            t0 = time.monotonic()
            response = self.client.get('/optimization/')
            elapsed = time.monotonic() - t0

        self.assertEqual(response.status_code, 200)
        self.assertLess(elapsed, 2.0)
        self.assertFalse(response.context['is_ai_prediction'])
        self.assertEqual(response.context['prediction_source'], 'local_heuristic')
        self.assertContains(response, 'Local Heuristic (Edge Mode)')
        self.assertNotContains(response, 'Local Heuristic (AI Offline)')
        mock_water.assert_not_called()

    def test_optimization_remote_ai_when_explicitly_enabled_and_healthy(self):
        """When OPTIMIZATION_USE_REMOTE_AI=true and AI is healthy, remote prediction is used."""
        os.environ['OPTIMIZATION_USE_REMOTE_AI'] = 'true'
        try:
            with patch('base.views.call_predict_water', return_value=(True, 4.25, None)) as mock_water:
                response = self.client.get('/optimization/')
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context['is_ai_prediction'])
            self.assertEqual(response.context['predicted_water'], 4.25)
            mock_water.assert_called_once()
        finally:
            os.environ.pop('OPTIMIZATION_USE_REMOTE_AI', None)

    @patch('base.grpc_client.wake_ai_service')
    @patch('base.grpc_client.wait_for_ai_service_ready')
    @patch('requests.post')
    def test_water_http_503_fails_fast_without_cold_start_or_wake(self, mock_post, mock_wait, mock_wake):
        """HTTP 503 on /predict/water must fail immediately without polling /health or waking SnapDeploy."""
        os.environ['AI_COLD_START_TIMEOUT'] = '120'
        try:
            mock_resp = MagicMock()
            mock_resp.status_code = 503
            mock_resp.headers = {"content-type": "text/html", "x-wake-page": "true"}
            mock_resp.text = "<html>Container is Sleeping</html>"
            mock_post.return_value = mock_resp

            success, liters, err = call_predict_water_http(
                "https://smartcrop-ai.example.com", 25.0, 50.0, 40.0, timeout=2.0
            )
            self.assertFalse(success)
            self.assertIsNone(liters)
            self.assertIn("503", err)
            self.assertEqual(mock_post.call_count, 1)
            mock_wait.assert_not_called()
            mock_wake.assert_not_called()
        finally:
            os.environ.pop('AI_COLD_START_TIMEOUT', None)

    @patch('base.grpc_client.wake_ai_service')
    @patch('base.grpc_client.wait_for_ai_service_ready')
    @patch('requests.post', side_effect=requests.exceptions.Timeout("Read timed out"))
    def test_water_http_timeout_fails_fast(self, mock_post, mock_wait, mock_wake):
        """Network timeout on /predict/water fails fast without retries."""
        success, liters, err = call_predict_water_http(
            "https://smartcrop-ai.example.com", 25.0, 50.0, 40.0, timeout=1.5
        )
        self.assertFalse(success)
        self.assertIsNone(liters)
        self.assertEqual(mock_post.call_count, 1)
        mock_wait.assert_not_called()
        mock_wake.assert_not_called()

    @patch('base.grpc_client.wake_ai_service')
    @patch('base.grpc_client.wait_for_ai_service_ready')
    @patch('requests.post', side_effect=requests.exceptions.ConnectionError("Connection refused"))
    def test_water_http_connection_error_fails_fast(self, mock_post, mock_wait, mock_wake):
        """ConnectionError on /predict/water fails fast without retries."""
        success, liters, err = call_predict_water_http(
            "https://smartcrop-ai.example.com", 25.0, 50.0, 40.0, timeout=1.5
        )
        self.assertFalse(success)
        self.assertIsNone(liters)
        self.assertEqual(mock_post.call_count, 1)
        mock_wait.assert_not_called()
        mock_wake.assert_not_called()

    def test_other_pages_do_not_call_water_prediction(self):
        """Dashboard, Analyze, History, and Edit Profile must never call call_predict_water."""
        with patch('base.views.call_predict_water') as mock_water:
            self.client.get('/dashbord/')
            self.client.get('/analyze/')
            self.client.get('/history/')
            self.client.get('/edit-profile/')
            mock_water.assert_not_called()


# =============================================================================
# SECURITY HARDENING & PERSISTENT HEARTBEAT TESTS
# =============================================================================

@override_settings(STORAGES=TEST_STORAGES, MEDIA_ROOT=_TEST_MEDIA_DIR)
class SecurityHardeningTests(TestCase):
    """Tests endpoint permissions, IoT token auth, image validation, and HTTP methods."""

    def setUp(self):
        self.user = User.objects.create_user(username='sec_user', password='pass123')
        self.staff = User.objects.create_user(username='sec_admin', password='pass123', is_staff=True)
        self.client = Client()

    def test_reset_iot_data_forbidden_for_ordinary_user(self):
        """Ordinary authenticated users cannot reset global IoT data (HTTP 403)."""
        from base.models import DeviceHeartbeat
        SensorData.objects.create(device_id='node_1', temperature=25.0, humidity=50.0, soil_moisture=40.0)
        DeviceHeartbeat.objects.create(device_id='node_1')

        self.client.login(username='sec_user', password='pass123')
        response = self.client.post('/optimization/reset/')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(SensorData.objects.count(), 1)
        self.assertEqual(DeviceHeartbeat.objects.count(), 1)

    def test_reset_iot_data_allowed_for_staff_post_only(self):
        """Staff users can reset IoT data via POST, while GET returns 405."""
        from base.models import DeviceHeartbeat
        SensorData.objects.create(device_id='node_1', temperature=25.0, humidity=50.0, soil_moisture=40.0)
        DeviceHeartbeat.objects.create(device_id='node_1')

        self.client.login(username='sec_admin', password='pass123')
        self.assertEqual(self.client.get('/optimization/reset/').status_code, 405)

        resp = self.client.post('/optimization/reset/')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(SensorData.objects.count(), 0)
        self.assertEqual(DeviceHeartbeat.objects.count(), 0)

    def test_iot_ingest_token_authentication_when_configured(self):
        """When IOT_INGEST_TOKEN is set, valid token is required."""
        import json
        os.environ['IOT_INGEST_TOKEN'] = 'super-secret-wokwi-token'
        payload = json.dumps({
            "device_id": "node_souss_agri_01",
            "sensors": {"air_temperature_c": 26.5, "air_humidity_percent": 58.0, "soil_moisture_percent": 42.0}
        })
        try:
            # Missing token -> 401
            r_missing = self.client.post('/api/iot-data/', data=payload, content_type='application/json')
            self.assertEqual(r_missing.status_code, 401)

            # Wrong token -> 401
            r_wrong = self.client.post(
                '/api/iot-data/', data=payload, content_type='application/json',
                HTTP_X_IOT_TOKEN='wrong-token'
            )
            self.assertEqual(r_wrong.status_code, 401)

            # Valid X-IoT-Token -> 200
            r_ok = self.client.post(
                '/api/iot-data/', data=payload, content_type='application/json',
                HTTP_X_IOT_TOKEN='super-secret-wokwi-token'
            )
            self.assertEqual(r_ok.status_code, 200)

            # Valid Bearer token -> 200
            r_bearer = self.client.post(
                '/api/iot-data/', data=payload, content_type='application/json',
                HTTP_AUTHORIZATION='Bearer super-secret-wokwi-token'
            )
            self.assertEqual(r_bearer.status_code, 200)
        finally:
            os.environ.pop('IOT_INGEST_TOKEN', None)

    @override_settings(DEBUG=False, IS_TESTING=False)
    def test_iot_ingest_fails_closed_in_production_without_token(self):
        """In production (DEBUG=False), unauthenticated IoT ingest is rejected (403)."""
        import json
        os.environ.pop('IOT_INGEST_TOKEN', None)
        os.environ.pop('IOT_ALLOW_UNAUTHENTICATED', None)
        payload = json.dumps({
            "device_id": "node_souss_agri_01",
            "sensors": {"air_temperature_c": 26.5, "air_humidity_percent": 58.0, "soil_moisture_percent": 42.0}
        })
        resp = self.client.post('/api/iot-data/', data=payload, content_type='application/json')
        self.assertEqual(resp.status_code, 403)

    def test_iot_ingest_invalid_payload_does_not_update_heartbeat(self):
        """Invalid sensor payload returns 400 and must NOT update DeviceHeartbeat."""
        import json
        from base.models import DeviceHeartbeat
        DeviceHeartbeat.objects.all().delete()

        bad_payload = json.dumps({
            "device_id": "node_souss_agri_01",
            "sensors": {"air_temperature_c": 999.0, "air_humidity_percent": -5.0, "soil_moisture_percent": 42.0}
        })
        resp = self.client.post('/api/iot-data/', data=bad_payload, content_type='application/json')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(DeviceHeartbeat.objects.count(), 0)

    def test_analyze_rejects_corrupted_or_non_image_file(self):
        """Uploading non-image bytes to /analyze/ returns 400 and does not call AI or save History."""
        self.client.login(username='sec_user', password='pass123')
        bad_file = SimpleUploadedFile("fake.jpg", b"not-an-image-at-all", content_type="image/jpeg")
        with patch('base.views.call_predict_disease') as mock_ai:
            resp = self.client.post('/analyze/', {'image': bad_file})
        self.assertEqual(resp.status_code, 400)
        mock_ai.assert_not_called()
        self.assertEqual(History.objects.filter(user=self.user).count(), 0)

    def test_logout_get_returns_405(self):
        """GET /logout/ returns HTTP 405 Method Not Allowed instead of crashing."""
        self.client.login(username='sec_user', password='pass123')
        resp = self.client.get('/logout/')
        self.assertEqual(resp.status_code, 405)


@override_settings(STORAGES=TEST_STORAGES, MEDIA_ROOT=_TEST_MEDIA_DIR)
class IoTPersistentHeartbeatTests(TestCase):
    """Verifies persistent PostgreSQL DeviceHeartbeat works independently of local cache."""

    def setUp(self):
        self.user = User.objects.create_user(username='hb_user', password='pass123')
        self.client = Client()
        self.client.login(username='hb_user', password='pass123')

    def test_persistent_heartbeat_survives_cache_clear_on_identical_readings(self):
        """
        Even if SensorData timestamp is stale and local cache is cleared (simulating
        a different Vercel Lambda instance), repeated identical Wokwi readings
        update DeviceHeartbeat in DB and keep Live IoT Mode active.
        """
        import json
        from django.core.cache import cache
        from django.utils import timezone as tz
        from datetime import timedelta
        from base.models import DeviceHeartbeat
        from base.views import get_iot_telemetry_state

        rec = SensorData.objects.create(
            device_id='node_souss_agri_01',
            temperature=26.5,
            humidity=58.0,
            soil_moisture=42.0
        )
        # Age the SensorData row beyond stale timeout (as happens when values don't change)
        SensorData.objects.filter(pk=rec.pk).update(timestamp=tz.now() - timedelta(seconds=120))

        payload = json.dumps({
            "device_id": "node_souss_agri_01",
            "sensors": {"air_temperature_c": 26.5, "air_humidity_percent": 58.0, "soil_moisture_percent": 42.0}
        })
        resp = self.client.post('/api/iot-data/', data=payload, content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['status'], 'ignored')

        # Clear local memory cache completely to simulate another Vercel serverless instance
        cache.clear()

        is_live, data, _, _ = get_iot_telemetry_state()
        self.assertTrue(is_live)
        self.assertEqual(DeviceHeartbeat.objects.filter(device_id='node_souss_agri_01').count(), 1)


@override_settings(STORAGES=TEST_STORAGES, MEDIA_ROOT=_TEST_MEDIA_DIR)
class InteractiveDemoModeTests(TestCase):
    """
    Verifies server-side rendering, per-user sessionStorage isolation keys,
    non-persistence of simulated values, and Live/Demo state transitions for
    Interactive IoT Demo Mode on Dashboard and Optimization.
    """

    def setUp(self):
        self.user_a = User.objects.create_user(username='sim_user_a', password='pass123')
        self.user_b = User.objects.create_user(username='sim_user_b', password='pass123')
        self.client = Client()
        self.client.login(username='sim_user_a', password='pass123')

    def test_dashboard_demo_mode_renders_interactive_simulator_and_defaults(self):
        """When Wokwi is offline, Dashboard renders Interactive IoT Simulator with exact slider specs."""
        resp = self.client.get('/dashbord/')
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')

        self.assertIn('Interactive IoT Simulator', html)
        self.assertIn('Reset Simulation', html)
        self.assertIn('Simulated Water Need', html)
        self.assertIn('Simulated Water Pump', html)
        self.assertIn('Simulated Servo Valve', html)
        self.assertIn('Local Heuristic (Edge Mode)', html)
        self.assertIn('min="-10" max="60" step="0.5" value="26.5"', html)
        self.assertIn('min="0" max="100" step="1" value="58"', html)
        self.assertIn('min="0" max="100" step="1" value="42"', html)
        self.assertIn('id="interactiveSimulatorSection" class="mb-5 "', html)
        self.assertNotIn('id="interactiveSimulatorSection" class="mb-5 d-none"', html)
        # No fake rows written to DB
        self.assertEqual(SensorData.objects.count(), 0)

    def test_dashboard_live_mode_hides_simulator(self):
        """When Wokwi is connected, simulator section has d-none and Live Data is shown."""
        SensorData.objects.create(
            device_id='node_souss_agri_01',
            temperature=28.0,
            humidity=55.0,
            soil_moisture=35.0
        )
        resp = self.client.get('/dashbord/')
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        self.assertIn('id="interactiveSimulatorSection" class="mb-5 d-none"', html)
        self.assertIn('Live Data', html)
        self.assertIn('IoT Device Connected', html)

    def test_optimization_demo_mode_label_and_real_history_preserved(self):
        """
        Optimization renders Edge Mode wording (never 'cold sleep'), passes is_live_iot=False
        when offline, keeps Recent IoT Telemetry backed by real SensorData, and never wakes AI.
        """
        from django.utils import timezone as tz
        from datetime import timedelta

        old_rec = SensorData.objects.create(
            device_id='node_souss_agri_01',
            temperature=21.5,
            humidity=62.0,
            soil_moisture=48.0
        )
        SensorData.objects.filter(pk=old_rec.pk).update(timestamp=tz.now() - timedelta(seconds=120))

        with patch('base.views.call_predict_water') as mock_water:
            resp = self.client.get('/optimization/')

        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.context['is_live_iot'])
        html = resp.content.decode('utf-8')
        self.assertIn('Estimated via local formula (Edge Mode)', html)
        self.assertNotIn('microservice in cold sleep', html)
        self.assertIn('21.5°C', html)
        self.assertIn('48.0%', html)
        mock_water.assert_not_called()

    def test_per_user_session_storage_key_isolation(self):
        """User A and User B receive distinct user-scoped sessionStorage keys."""
        html_a = self.client.get('/dashbord/').content.decode('utf-8')
        self.assertIn('smartcrop_iot_sim_v1_user_', html_a)
        self.assertIn(f'const USER_ID = "{self.user_a.id}";', html_a)
        self.client.logout()
        self.client.login(username='sim_user_b', password='pass123')
        html_b = self.client.get('/dashbord/').content.decode('utf-8')
        self.assertIn(f'const USER_ID = "{self.user_b.id}";', html_b)
        self.assertNotEqual(self.user_a.id, self.user_b.id)
