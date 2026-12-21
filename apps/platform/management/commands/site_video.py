"""The public website's tour video, put in place from the server.

    manage.py site_video put /tmp/hospital-admin-demo.webm --poster /tmp/hospital-admin-demo.png
    manage.py site_video show
    manage.py site_video remove

A video is far bigger than the console's upload limit, so it comes in this way. Once one is in
place, the home page shows a "Watch the tour" button and the video under the first screen.
"""

from pathlib import Path

from django.core.files import File
from django.core.management.base import BaseCommand, CommandError

from apps.core import uploads
from apps.platform.models import PlatformIdentity

#: What each kind of video file starts with: WebM's EBML header, and MP4's "ftyp" box at byte 4.
VIDEO_FILES = {".webm": (0, b"\x1a\x45\xdf\xa3"), ".mp4": (4, b"ftyp")}


def _check_video(path):
    ending = path.suffix.lower()
    if ending not in VIDEO_FILES:
        raise CommandError(f"A video has to be one of: {', '.join(VIDEO_FILES)}.")
    offset, magic = VIDEO_FILES[ending]
    with path.open("rb") as handle:
        head = handle.read(offset + len(magic))
    if head[offset:] != magic:
        raise CommandError(f"{path.name} is not a {ending[1:]} video.")


class Command(BaseCommand):
    help = "Put the public website's tour video in place, show it, or take it away."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["put", "show", "remove"])
        parser.add_argument("video", nargs="?", help="The video file (put): .webm or .mp4.")
        parser.add_argument("--poster", help="A picture shown before the video plays: PNG, JPG or WebP.")

    def handle(self, *args, action, video, poster, **options):
        identity = PlatformIdentity.current() or PlatformIdentity.objects.create()
        identity = PlatformIdentity.objects.get(pk=identity.pk)

        if action == "show":
            if not identity.demo_video:
                self.stdout.write("No video on the website.")
                return
            size = round(identity.demo_video.size / (1024 * 1024), 1)
            self.stdout.write(f"{identity.demo_video.name} ({size} MB)")
            self.stdout.write(f"picture: {identity.demo_poster.name or '-'}")
            return

        if action == "remove":
            for field in ("demo_video", "demo_poster"):
                getattr(identity, field).delete(save=False)
            identity.save()
            self.stdout.write("The website has no video now.")
            return

        if not video:
            raise CommandError("Give the video file: manage.py site_video put <file> [--poster <picture>].")
        source = Path(video)
        if not source.is_file():
            raise CommandError(f"No file at {source}.")
        _check_video(source)
        if poster:
            picture = Path(poster)
            if not picture.is_file():
                raise CommandError(f"No file at {picture}.")
            with picture.open("rb") as handle:
                try:
                    uploads.check_image(File(handle, name=picture.name))
                except Exception as error:
                    reason = "; ".join(getattr(error, "messages", [str(error)]))
                    raise CommandError(f"{picture.name}: {reason}") from error

        old_video, old_poster = identity.demo_video.name, identity.demo_poster.name
        with source.open("rb") as handle:
            identity.demo_video.save(source.name, File(handle), save=False)
        if poster:
            with Path(poster).open("rb") as handle:
                identity.demo_poster.save(Path(poster).name, File(handle), save=False)
        identity.save()
        storage = identity.demo_video.storage
        for name in (old_video, old_poster if poster else ""):
            if name and name not in (identity.demo_video.name, identity.demo_poster.name):
                storage.delete(name)
        size = round(identity.demo_video.size / (1024 * 1024), 1)
        self.stdout.write(f"The website shows the video now: {identity.demo_video.name} ({size} MB).")
