"""Layout of the disk image, read by dmgbuild."""
app = defines["app"]  # noqa: F821
files, symlinks = [app], {"Applications": "/Applications"}
icon, background = defines["icon"], defines["background"]  # noqa: F821
format, filesystem = "ULMO", "APFS"
window_rect = ((240, 160), (640, 420))
icon_size, text_size = 128, 13
icon_locations = {"Z7 Color Lab.app": (170, 190), "Applications": (470, 190)}
default_view, show_toolbar, show_status_bar, show_sidebar, show_pathbar = "icon-view", False, False, False, False
