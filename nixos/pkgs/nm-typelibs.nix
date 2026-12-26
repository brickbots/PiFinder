# GI_TYPELIB_PATH for Python code that uses NetworkManager through libnm.
{ pkgs }:
pkgs.lib.makeSearchPath "lib/girepository-1.0" [
  pkgs.networkmanager
  pkgs.glib.out # .out has the typelibs, not glib-bin
  pkgs.gobject-introspection
]
