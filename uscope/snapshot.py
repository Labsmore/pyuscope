"""
Front end independent snapshot naming and capture
Used by Argus (ImagingTaskWidget) and headless front ends (ex: web server)
"""

from uscope.util import utcnow

import os

# Formats the snapshot UIs offer
SNAPSHOT_EXTENSIONS = (".jpg", ".tif")


def snapshot_fn(user, extension, parent):
    """
    Unused file name in parent: <date>_<user>[_<n>]<extension>
    """
    # 2020-08-12_06-46-21
    prefix = utcnow().isoformat().replace('T', '_').replace(
        ':', '-').split('.')[0] + "_"

    mod = None
    while True:
        mod_str = ''
        if mod:
            mod_str = '_%u' % mod
        fn_full = os.path.join(parent, prefix + user + mod_str + extension)
        if os.path.exists(fn_full):
            if mod is None:
                mod = 1
            else:
                mod += 1
            continue
        return fn_full


def check_user_basename(user):
    """
    Reject names that would escape the output directory (remote clients)
    """
    if not user or "/" in user or "\\" in user or user.startswith("."):
        raise ValueError(f"Invalid file name {user!r}")


def snapshot_processing_options(usc,
                                save_filename,
                                add_scalebar=False,
                                qr_regex=None):
    """
    Imager processing_options to capture and save a snapshot to save_filename
    qr_regex: append the first matching QR code in the image to the file name
    """
    options = {}
    options["save_filename"] = save_filename
    if os.path.splitext(save_filename)[1] == ".jpg":
        options["save_quality"] = usc.imager.save_quality()
    options["scale_factor"] = usc.imager.scalar()

    plugins = {}
    if add_scalebar:
        plugins["annotate-scalebar"] = {}
    options["plugins"] = plugins
    if qr_regex:
        options["qr_regex"] = qr_regex
    return options


def capture_snapshot(microscope, processing_options, mode="composite"):
    """
    Capture and save a snapshot. Blocking, call from a worker thread
    Returns the CapturedImage, meta["save_filename"] is the file written
    (can differ from the requested name, ex: QR code suffix)
    """
    capim = microscope.imager_ts().get_by_mode(
        mode=mode, processing_options=processing_options)
    # Imagers without a processing pipeline (ex: MockImager) don't save
    if not (capim.meta and "save_filename" in capim.meta):
        save_filename = processing_options["save_filename"]
        kwargs = {}
        if "save_quality" in processing_options:
            kwargs["quality"] = processing_options["save_quality"]
        capim.save(save_filename, **kwargs)
        capim.set_meta_kv("save_filename", save_filename)
    filename = capim.meta["save_filename"]
    microscope.log(f"Snapshot: saved to {filename}")
    return capim


def take_snapshot(microscope,
                  user,
                  extension,
                  parent,
                  add_scalebar=False,
                  qr_regex=None,
                  mode="composite"):
    """
    Name, capture and save a snapshot into directory parent
    Blocking, call from a worker thread
    """
    if extension not in SNAPSHOT_EXTENSIONS:
        raise ValueError(f"Unsupported snapshot format {extension}")
    check_user_basename(user)
    if not os.path.isdir(parent):
        os.makedirs(parent)
    options = snapshot_processing_options(microscope.usc,
                                          save_filename=snapshot_fn(
                                              user=user,
                                              extension=extension,
                                              parent=parent),
                                          add_scalebar=add_scalebar,
                                          qr_regex=qr_regex)
    return capture_snapshot(microscope, options, mode=mode)
