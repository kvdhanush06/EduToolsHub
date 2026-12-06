"""
URL configuration for edutoolshub project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from dashboard import views as dash_views
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from django.views.generic import RedirectView

urlpatterns = [
    path("health/", dash_views.health, name="health"),
    path(
        "favicon.ico",
        RedirectView.as_view(url=f"{settings.STATIC_URL}images/pwa-icon.svg", permanent=True),
    ),
    path("admin/", admin.site.urls),
    path("", include("dashboard.urls")),
    path("register/", dash_views.register, name="register"),
    path("profile/", dash_views.profile, name="profile"),
    path(
        "login/",
        auth_views.LoginView.as_view(template_name="dashboard/login.html"),
        name="login",
    ),
    path(
        "logout/",
        auth_views.LogoutView.as_view(template_name="dashboard/logout.html"),
        name="logout",
    ),
] + static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)

handler404 = dash_views.custom_404
handler500 = dash_views.custom_500
