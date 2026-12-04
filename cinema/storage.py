"""Disk-space checks shared by every writer under the data volume."""
import os


def free_bytes(path):
    disk = os.statvfs(path)
    return disk.f_bavail * disk.f_frsize


def has_room(path, incoming, reserve):
    """True if `incoming` more bytes still leave at least `reserve` bytes free."""
    return free_bytes(path) - incoming >= reserve
