from django.urls import path

from .views import RouteOptimizationView, route_map_view

urlpatterns = [
    path('route/', RouteOptimizationView.as_view(), name='route-optimize'),
    path('route/map/<str:route_id>/', route_map_view, name='route-map'),
]
