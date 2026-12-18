from django.urls import path

from accounts import views

app_name = 'accounts'

urlpatterns = [
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('switch-view/', views.switch_view_mode, name='switch_view'),
    path('register/', views.student_register_view, name='register'),
    path('google/callback/', views.google_callback_view, name='google_callback'),
    path('google/onboarding/', views.google_onboarding_view, name='google_onboarding'),
    path('password-reset/', views.password_reset_request_view, name='password_reset_request'),
    path('password-reset/<str:token>/', views.password_reset_confirm_view, name='password_reset_confirm'),
    path('profile/', views.profile_view, name='profile'),
]
