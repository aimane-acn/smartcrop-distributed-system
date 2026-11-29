from django.urls import path
from . import views
from django.conf import settings
from django.conf.urls.static import static

urlpatterns = [
    path('',views.home,name='home'),
    path('dashbord/',views.dashbord,name='dashbord'),
    path('signup/',views.signup,name='signup'),
    path('login/',views.login_view,name='login'),
    path('accounts/login/',views.login_view),
    path('logout/',views.logout_view,name='logout'),
    path("edit-profile/", views.edit_profile, name="edit_profile"),
    path("history/", views.history, name="history"),
    path("history/delete/<int:pk>/", views.delete_history, name="delete_history"),
    path("history/clear/", views.clear_all_history, name="clear_all_history"),
    path("analyze/", views.analyze_image, name="analyze_image"),
    path("api/ai/status/", views.ai_status, name="ai_status"),
    path("api/ai/wake/", views.ai_wake, name="ai_wake"),
    path("api/iot-status/", views.iot_status, name="iot_status"),
    path("api/iot-data/", views.iot_data_ingest, name="iot_data_ingest"),
    path("iot-data/", views.iot_data_ingest, name="iot_data_ingest_root"),
    path("optimization/", views.optimization_dashboard, name="optimization"),
    path("optimization/reset/", views.reset_iot_data, name="reset_iot_data"),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)