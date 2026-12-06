"""Conserva le credenziali Bybit Demo con la protezione DPAPI del profilo Windows."""

import ctypes
import json
import os
from ctypes import wintypes
from pathlib import Path
from tempfile import NamedTemporaryFile

# Le chiavi sono esterne alla cartella del progetto e sono leggibili dal profilo Windows che le ha salvate.
PATH = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "TradingL2S2" / "bybit-demo.dpapi"


class CredentialError(ValueError):
    """Segnala che le credenziali mancano, sono illeggibili o non possono essere protette."""
    pass


class Blob(ctypes.Structure):
    """Rappresenta un buffer di byte nel formato usato dalle funzioni Windows DPAPI."""
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def protect(data, *, decrypt=False):
    """Protegge o recupera i byte tramite le API di Windows nel profilo utente."""
    if os.name != "nt":
        raise CredentialError("Il salvataggio delle chiavi Bybit Demo richiede Windows.")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    args = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    function.argtypes = args
    function.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = Blob(len(data), buffer)
    result = Blob()
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise CredentialError("Windows non riesce ad aprire o proteggere le chiavi Bybit Demo. Ripeti configure.")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        # Windows alloca il buffer di uscita. Va liberato anche se la copia fallisce.
        kernel.LocalFree(result.data)


def save_credentials(key, secret):
    """Cifra la coppia di chiavi e sostituisce il file locale in modo atomico."""
    encrypted = protect(json.dumps([key, secret]).encode())
    PATH.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=PATH.parent, delete=False) as file:
        temp = Path(file.name)
        file.write(encrypted)
    try:
        # Completa prima la scrittura del file temporaneo, poi sostituisci quello in uso.
        temp.replace(PATH)
    finally:
        temp.unlink(missing_ok=True)


def load_credentials():
    """Decifra e convalida la coppia di chiavi salvata."""
    if not PATH.is_file():
        raise CredentialError("Configura prima le API con python bybit_demo.py configure.")
    try:
        key, secret = json.loads(protect(PATH.read_bytes(), decrypt=True))
    except (OSError, UnicodeError, ValueError) as error:
        raise CredentialError("Chiavi Bybit Demo non leggibili. Ripeti python bybit_demo.py configure.") from error
    if not isinstance(key, str) or not isinstance(secret, str) or not key or not secret:
        raise CredentialError("Chiavi Bybit Demo non valide. Ripeti configure.")
    return key, secret
