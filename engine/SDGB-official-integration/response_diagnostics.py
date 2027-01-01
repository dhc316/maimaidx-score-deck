"""Public diagnostics retain server fields but redact authentication/identity values."""
import re
def safe_response(value):
    if isinstance(value,dict):return {k:('[REDACTED]' if re.search(r'token|cookie|password|access.?code|qr|auth|sega.?id|user.?name|user.?id|login.?id|playlog.?id|keychip|full_serial|client_?id|session_?id|secret|api_?key',k,re.I) else safe_response(v)) for k,v in value.items()}
    if isinstance(value,list):return [safe_response(v) for v in value]
    return value
