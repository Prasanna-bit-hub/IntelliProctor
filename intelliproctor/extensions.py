"""Flask extension singletons, initialised in create_app()."""

import ipaddress

from flask import current_app, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import LoginManager
from flask_socketio import SocketIO
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def client_ip() -> str:
    """The address to rate-limit by: CLIENT_IP_HEADER if configured, else the peer."""
    header = current_app.config["CLIENT_IP_HEADER"]
    if header:
        try:
            address = ipaddress.ip_address(request.headers.get(header, "").strip())
        except ValueError:
            return get_remote_address()
        if address.version == 6:  # one household or phone usually owns a whole /64
            return str(ipaddress.ip_network((address, 64), strict=False))
        return str(address)
    return get_remote_address()


db = SQLAlchemy(model_class=Base)
socketio = SocketIO()
login_manager = LoginManager()
csrf = CSRFProtect()
limiter = Limiter(key_func=client_ip)
