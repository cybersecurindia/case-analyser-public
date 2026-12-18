"""Exceptions raised by :mod:`analyser.image`.

Every error carries enough context for an exception report: the image path, and for read failures the byte
offset (relative to the object named in ``where``) and length that could not be read.
"""
from __future__ import annotations


class ImageError(Exception):
    """Base class. ``str(err)`` is a complete, human-readable sentence suitable for a report."""

    def __init__(self, message: str, *, path: str | None = None, offset: int | None = None,
                 length: int | None = None, where: str | None = None):
        super().__init__(message)
        self.message = message
        self.path = path
        self.offset = offset
        self.length = length
        self.where = where

    def to_dict(self) -> dict:
        return {"error": type(self).__name__, "message": self.message, "path": self.path,
                "offset": self.offset, "length": self.length, "where": self.where}


class UnsupportedImageError(ImageError):
    """The file is not a recognised image format, or a needed library is not installed."""


class CorruptImageError(ImageError):
    """The image (or a structure inside it) is damaged or truncated."""


class MissingSegmentError(CorruptImageError):
    """A segment / extent / parent file of a multi-file image is missing."""


class ImageReadError(ImageError):
    """Data could not be read (unreadable sector, checksum error, truncated segment, data run outside volume)."""


class VolumeLockedError(ImageError):
    """An encrypted volume (BitLocker / LUKS) could not be unlocked with the supplied keys."""


class OperationCancelled(ImageError):
    """A long-running operation (hashing) was cancelled by the caller."""
