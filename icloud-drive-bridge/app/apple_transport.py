"""Bounded Apple HTTPS calls; standard certificate checks and TLS 1.3 retained."""
import ssl
import logging
import time
from urllib.parse import urlsplit
from requests.adapters import HTTPAdapter


LOGGER=logging.getLogger('icloud_bridge.apple')
LOGGER.setLevel(logging.INFO)
if not LOGGER.handlers:
    handler=logging.StreamHandler()
    handler.setFormatter(logging.Formatter('%(levelname)s: %(message)s'))
    LOGGER.addHandler(handler)
LOGGER.propagate=False


class AppleAdapter(HTTPAdapter):
    def init_poolmanager(self,*args,**kwargs):
        context=ssl.create_default_context()
        # Avoid oversized hybrid-PQ ClientHello packets dropped by some network paths.
        # X25519 supports TLS 1.3 without weakening certificate verification.
        context.set_ecdh_curve('X25519')
        kwargs['ssl_context']=context
        return super().init_poolmanager(*args,**kwargs)

    def send(self,request,**kwargs):
        if kwargs.get('timeout') is None:kwargs['timeout']=(10,30)
        started=time.monotonic()
        host=urlsplit(request.url).hostname
        LOGGER.info('Apple HTTPS start: %s',host)
        try:
            response=super().send(request,**kwargs)
            LOGGER.info('Apple HTTPS complete: %s HTTP %s in %.1fs',host,response.status_code,time.monotonic()-started)
            return response
        except Exception as error:
            LOGGER.warning('Apple HTTPS failed: %s %s in %.1fs',host,type(error).__name__,time.monotonic()-started)
            raise


def configure_session(api):
    api.session.mount('https://',AppleAdapter(max_retries=0,pool_connections=4,pool_maxsize=4))
