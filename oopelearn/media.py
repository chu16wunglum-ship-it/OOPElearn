"""Serves uploaded media with byte-range support, keeping answer keys private."""

import mimetypes
import posixpath
import re
from pathlib import Path

from django.conf import settings
from django.core.exceptions import PermissionDenied, SuspiciousFileOperation
from django.http import Http404, HttpResponse, StreamingHttpResponse
from django.utils._os import safe_join
from django.views.static import serve

# Source documents with the answers marked in them.
TEACHER_ONLY_FOLDERS = {'exam', 'pretest', 'quiz_sources'}
RANGE_RE = re.compile(r'^bytes=(\d*)-(\d*)$')
CHUNK_SIZE = 64 * 1024


def _read(path, start, length):
    with path.open('rb') as handle:
        handle.seek(start)
        while length > 0:
            chunk = handle.read(min(CHUNK_SIZE, length))
            if not chunk:
                break
            length -= len(chunk)
            yield chunk


def serve_media(request, path):
    relative = posixpath.normpath(path).lstrip('/')
    try:
        full = Path(safe_join(settings.MEDIA_ROOT, relative))
    except (SuspiciousFileOperation, ValueError):
        raise Http404
    # Compare case-insensitively: some filesystems would serve "EXAM/" as "exam/".
    if relative.split('/', 1)[0].lower() in TEACHER_ONLY_FOLDERS:
        if not (request.user.is_authenticated and (request.user.is_teacher or request.user.is_staff)):
            raise PermissionDenied('ไฟล์นี้สำหรับครูผู้สอนเท่านั้น')

    match = RANGE_RE.match(request.headers.get('Range', ''))
    if not match or not any(match.groups()) or not full.is_file():
        response = serve(request, relative, document_root=settings.MEDIA_ROOT)
        response['Accept-Ranges'] = 'bytes'
        return response

    size = full.stat().st_size
    first, last = match.groups()
    if first:
        start, end = int(first), min(int(last), size - 1) if last else size - 1
    else:
        start, end = max(size - int(last), 0), size - 1
    if start > end or start >= size:
        response = HttpResponse(status=416)
        response['Content-Range'] = f'bytes */{size}'
        return response

    length = end - start + 1
    response = StreamingHttpResponse(
        _read(full, start, length), status=206,
        content_type=mimetypes.guess_type(full.name)[0] or 'application/octet-stream',
    )
    response['Content-Length'] = str(length)
    response['Content-Range'] = f'bytes {start}-{end}/{size}'
    response['Accept-Ranges'] = 'bytes'
    return response
