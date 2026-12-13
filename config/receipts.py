import os

from django.core.files.storage import FileSystemStorage
from django.http import FileResponse, Http404
from rest_framework.exceptions import APIException, ValidationError


# Decimal KB, identical to the browser and native app. This cap applies to
# each new file, not multipart overhead or previously stored documents.
MAX_RECEIPT_BYTES = 300_000
RECEIPT_TOO_LARGE = 'Receipt exceeds 300 KB. Update or refresh the app and choose the photo again.'


def validate_receipt(upload):
    if upload and upload.size > MAX_RECEIPT_BYTES:
        raise ValidationError(RECEIPT_TOO_LARGE)
    image = getattr(upload, 'image', None)
    if image and image.width * image.height > 20000000:
        raise ValidationError('Choose an image under 20 megapixels.')
    return upload


class ReceiptUnavailable(APIException):
    status_code = 503
    default_detail = 'We could not save the receipt. Please retry this order shortly.'
    default_code = 'receipt_unavailable'


def confirm_receipt(file, expected_size):
    """Check storage before acknowledging a new paid-by-receipt checkout."""
    if not file or not expected_size or file.size != expected_size:
        raise OSError("Incomplete receipt")
    if isinstance(file.storage, FileSystemStorage):
        # The storage backend has closed its writer. Flush both the content
        # and directory entry before the surrounding database transaction commits.
        with open(file.path, 'rb') as saved:
            os.fsync(saved.fileno())
        if hasattr(os, 'O_DIRECTORY'):
            directory = os.open(os.path.dirname(file.path), os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)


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
