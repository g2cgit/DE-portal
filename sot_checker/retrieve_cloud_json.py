#!/usr/bin/env python
"""Download one JSON object from Google Cloud Storage into Data_Load."""

from __future__ import print_function

import os
import shutil
import subprocess
import tempfile

try:
    from urllib.parse import unquote, urlsplit
except ImportError:  # Python 2
    from urllib import unquote
    from urlparse import urlsplit

try:
    string_types = (basestring,)
except NameError:  # Python 3
    string_types = (str,)


# Set the cloud URI before running this script. Change mother_folder if needed.
mother_folder = "Data_Load" # Please default to this. Replace only if you need to create a separate folder.
bucket_file_path = "gs://barkr-proprietary-data/GPU/Final_Dataset/sot_adjusted_gpu_remapped_snapshot_scraping.json" # Copy the Cloud Storage URI of the actual file from GCP.


EXPECTED_BUCKET = "barkr-proprietary-data"
ASSET_CLASSES = {
    "Artwork",
    "Watch",
    "Jewelry",
    "Card",
    "Car",
    "Memorabilia",
    "GPU",
    "Jet",
    "Yacht",
    "Real_Estate",
    "Robotics",
}


class ConfigurationError(ValueError):
    """Raised when a user-editable setting is invalid."""


def parse_cloud_uri(cloud_uri):
    """Return the destination subfolder and filename for a GCS object URI."""
    if not isinstance(cloud_uri, string_types) or not cloud_uri.strip():
        raise ConfigurationError("bucket_file_path must be set to a gs:// URI")

    cloud_uri = cloud_uri.strip()
    parsed = urlsplit(cloud_uri)
    if parsed.scheme != "gs" or not parsed.netloc:
        raise ConfigurationError(
            "Invalid Google Cloud Storage URI {!r}; expected "
            "gs://bucket/path/file.json".format(cloud_uri)
        )
    if parsed.query or parsed.fragment:
        raise ConfigurationError("bucket_file_path must not contain a query or fragment")

    object_path = unquote(parsed.path.lstrip("/"))
    path_parts = tuple(part for part in object_path.split("/") if part)
    if not path_parts or object_path.endswith("/"):
        raise ConfigurationError("bucket_file_path must point to a file, not a folder")

    filename = path_parts[-1]
    if not filename.lower().endswith(".json"):
        raise ConfigurationError("bucket_file_path must point to a .json file")

    asset_class = "Unidentified"
    if (
        parsed.netloc == EXPECTED_BUCKET
        and len(path_parts) >= 2
        and path_parts[0] in ASSET_CLASSES
    ):
        asset_class = path_parts[0]

    return asset_class, filename


def resolve_mother_folder(folder):
    """Resolve relative output folders from the directory containing this script."""
    if not isinstance(folder, string_types) or not folder.strip():
        raise ConfigurationError("mother_folder must be a non-empty folder path")

    folder_path = os.path.expanduser(folder)
    if not os.path.isabs(folder_path):
        script_directory = os.path.dirname(os.path.abspath(__file__))
        folder_path = os.path.join(script_directory, folder_path)
    return os.path.abspath(folder_path)


def find_gcloud():
    """Return the gcloud executable path, if it is on PATH."""
    which = getattr(shutil, "which", None)
    if which is not None:
        return which("gcloud")

    # shutil.which was added in Python 3.3.
    from distutils.spawn import find_executable

    return find_executable("gcloud")


def prepare_gcloud_environment():
    """Return a writable gcloud environment and any temporary config root."""
    environment = os.environ.copy()
    environment["CLOUDSDK_CORE_DISABLE_FILE_LOGGING"] = "1"

    # Respect an explicitly selected Cloud SDK configuration directory.
    if environment.get("CLOUDSDK_CONFIG"):
        return environment, None

    config_directory = os.path.expanduser(os.path.join("~", ".config", "gcloud"))
    if not os.path.isdir(config_directory):
        return environment, None

    try:
        filesystem = os.statvfs(config_directory)
        available_bytes = filesystem.f_bavail * filesystem.f_frsize
    except (AttributeError, OSError):
        available_bytes = 0

    # gcloud refreshes its credential database even for a download. When the
    # home filesystem is full, use a private copy on the system temp filesystem.
    if available_bytes >= 1024 * 1024:
        return environment, None

    temporary_root = tempfile.mkdtemp(prefix="barkr-gcloud-config.")
    temporary_config = os.path.join(temporary_root, "gcloud")
    try:
        shutil.copytree(config_directory, temporary_config)
    except Exception:
        shutil.rmtree(temporary_root, ignore_errors=True)
        raise

    environment["CLOUDSDK_CONFIG"] = temporary_config
    environment["TMPDIR"] = temporary_root
    environment["TEMP"] = temporary_root
    environment["TMP"] = temporary_root
    return environment, temporary_root


def download_json(cloud_uri, folder):
    """Download a GCS JSON object and return its final local path."""
    asset_class, filename = parse_cloud_uri(cloud_uri)
    destination_directory = os.path.join(resolve_mother_folder(folder), asset_class)
    if not os.path.isdir(destination_directory):
        try:
            os.makedirs(destination_directory)
        except OSError:
            if not os.path.isdir(destination_directory):
                raise
    destination = os.path.join(destination_directory, filename)

    gcloud = find_gcloud()
    if gcloud is None:
        raise RuntimeError(
            "The gcloud command was not found. Install the Google Cloud CLI and authenticate it first."
        )

    temporary_file = tempfile.NamedTemporaryFile(
        prefix=".{}.".format(filename),
        suffix=".download",
        dir=destination_directory,
        delete=False,
    )
    temporary_path = temporary_file.name
    temporary_file.close()
    gcloud_environment = None
    temporary_config_root = None

    try:
        gcloud_environment, temporary_config_root = prepare_gcloud_environment()
        subprocess.check_call(
            [gcloud, "storage", "cp", cloud_uri.strip(), str(temporary_path)],
            env=gcloud_environment,
        )
        if hasattr(os, "replace"):
            os.replace(temporary_path, destination)
        else:
            os.rename(temporary_path, destination)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            "Cloud download failed with exit code {}. Check the URI, your network "
            "connection, and Google Cloud permissions.".format(exc.returncode)
        )
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)
        if temporary_config_root is not None:
            shutil.rmtree(temporary_config_root, ignore_errors=True)

    return destination


def main():
    try:
        destination = download_json(bucket_file_path, mother_folder)
    except (ConfigurationError, OSError, RuntimeError) as exc:
        print("Error: {}".format(exc))
        return 1

    print("Downloaded {} to {}".format(bucket_file_path.strip(), destination))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
