from django.urls import path
from . import views, orders

urlpatterns = [
    path("orders/", orders.SubmitOrder.as_view(), name="shop-submit-order"),
    path("order-status/", orders.OrderStatus.as_view(), name="shop-order-status"),
    path("staff/orders/", orders.StaffOrders.as_view(), name="shop-staff-orders"),
    path("staff/orders/<int:order_id>/review/", orders.ReviewOrder.as_view(), name="shop-review-order"),
    path("info/", views.ShopInfo.as_view(), name="shop-info"),
    path("login/", views.ShopLogin.as_view(), name="shop-login"),
    path("products/", views.ShopProducts.as_view(), name="shop-products"),
    path("products/<int:product_id>/", views.ShopProduct.as_view(), name="shop-product"),
    path("photos/<int:product_id>/", views.ShopPhoto.as_view(), name="shop-photo"),
]
