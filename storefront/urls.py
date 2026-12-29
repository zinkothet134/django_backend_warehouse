from django.urls import path
from . import views

urlpatterns = [
    path("info/", views.ShopInfo.as_view(), name="shop-info"),
    path("login/", views.ShopLogin.as_view(), name="shop-login"),
    path("products/", views.ShopProducts.as_view(), name="shop-products"),
    path("products/<int:product_id>/", views.ShopProduct.as_view(), name="shop-product"),
    path("photos/<int:product_id>/", views.ShopPhoto.as_view(), name="shop-photo"),
]
