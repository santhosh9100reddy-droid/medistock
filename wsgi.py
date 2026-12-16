"""Production WSGI entry point for Gunicorn on Amazon EC2."""

from app import create_app

application = create_app()
app = application
