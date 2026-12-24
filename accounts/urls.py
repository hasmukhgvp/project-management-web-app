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
    path('users/', views.user_list, name='user_list'),
    path('users/new/', views.user_create, name='user_create'),
    path('users/<int:pk>/edit/', views.user_edit, name='user_edit'),
    path('users/<int:pk>/toggle-active/', views.user_toggle_active, name='user_toggle_active'),
    path('users/<int:pk>/unlock/', views.user_unlock, name='user_unlock'),
    path('users/<int:pk>/delete/', views.user_delete, name='user_delete'),
]
