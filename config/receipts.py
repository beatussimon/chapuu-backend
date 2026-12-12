from django.http import FileResponse, Http404
from rest_framework.exceptions import ValidationError


def validate_receipt(upload):
    if upload and upload.size > 5 * 1024 * 1024:
        raise ValidationError('Choose an image up to 5 MiB.')
    image = getattr(upload, 'image', None)
    if image and image.width * image.height > 20000000:
        raise ValidationError('Choose an image under 20 megapixels.')
    return upload


def receipt_response(file):
    if not file:
        raise Http404
    try:
        response = FileResponse(file.open('rb'), content_type='application/octet-stream')
    except FileNotFoundError:
        raise Http404
    response['Cache-Control'] = 'private, no-store'
    response['X-Content-Type-Options'] = 'nosniff'
    response['Content-Security-Policy'] = "default-src 'none'; sandbox"
    return response
