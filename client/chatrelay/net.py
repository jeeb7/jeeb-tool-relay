"""HTTPS settings shared by every network call in the app.

Frozen apps (PyInstaller) don't always find the computer's trusted certificates, which shows up as
CERTIFICATE_VERIFY_FAILED, most often on Windows. So the app trusts both the system's own list
(which also covers antivirus/company proxies that add their own certificate there) and the bundled
certifi list (a current copy of the standard web certificates).
"""

import ssl

_context = None


def ssl_context():
    global _context
    if _context is None:
        ctx = ssl.create_default_context()  # the system's trusted certificates
        try:
            import certifi

            ctx.load_verify_locations(cafile=certifi.where())
        except Exception:  # certifi missing: the system list alone
            pass
        _context = ctx
    return _context
