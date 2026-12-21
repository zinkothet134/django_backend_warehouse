from django.db import transaction
from django.urls import path
from . import views

urlpatterns = [
    path('status/', views.ChannelStatus.as_view()),
    path('test/', views.ChannelTest.as_view()),
    path('setup/', views.ChannelSetup.as_view()),
    path('products/', views.CatalogSearch.as_view()),
    path('products/<int:product_id>/', views.CatalogProduct.as_view()),
    path('preview/', views.PostPreview.as_view()),
    path('publish/', transaction.non_atomic_requests(views.PublishPost.as_view())),
    path('posts/', views.PostHistory.as_view()),
    path('posts/<uuid:post_id>/', views.PostDetail.as_view()),
    path('webhook/<str:key>/', views.channel_webhook, name='viber-webhook'),
    path('images/<uuid:media_id>.jpeg', views.post_image, name='viber-post-image'),
]
