"""Bounded Apple HTTPS calls; standard certificate checks and a compatible TLS 1.2 client path."""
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
        # This network path stalls on Apple's authenticated POST endpoints over
        # TLS 1.3, while TLS 1.2 returns normally. Only outbound Apple requests
        # use this context; public HTTPS policy remains owned by the TLS proxy.
        context.minimum_version=ssl.TLSVersion.TLSv1_2
        context.maximum_version=ssl.TLSVersion.TLSv1_2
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
