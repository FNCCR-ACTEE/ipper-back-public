"""Async zeep SOAP clients for the Enedis SGE B2B services.

One lazy module-level client is kept per SGE service (consulter-dtc,
consulter-mesures): parsing a WSDL is expensive (several XSD imports) and the
result is stable. The HTTPS endpoint baked into each WSDL is overridden at
construction to point directly at the configured SGE environment; the
application performs the mTLS handshake itself with an embedded client
certificate (key + cert) and validates the SGE server against a provided CA.

Per-call response envelopes are captured into a ContextVar so concurrent
requests do not overwrite each other.
"""

import asyncio
import contextvars
import logging
import os
from pathlib import Path
import ssl
import tempfile

import httpx
from zeep import AsyncClient, Plugin
from zeep.transports import AsyncTransport

from app.core.settings import EnedisSgeSettings, get_enedis_sge_settings


logger = logging.getLogger(__name__)

_WSDL_DIR = Path(__file__).resolve().parent / "wsdl" / "Services"
DTC_WSDL_PATH = str(
    _WSDL_DIR
    / "ConsultationDonneesTechniquesContractuelles"
    / "ConsultationDonneesTechniquesContractuelles-v1.0-2024.wsdl"
)
MESURES_WSDL_PATH = str(
    _WSDL_DIR
    / "ConsultationMesuresDetaillees"
    / "ADAM.ConsulterMesuresServiceReadV3-2024.wsdl"
)

_RESPONSE_ENVELOPE: contextvars.ContextVar = contextvars.ContextVar(
    "sge_response_envelope"
)
_CLIENT_LOCK = asyncio.Lock()
_clients: dict[str, AsyncClient] = {}


class _CaptureEnvelopePlugin(Plugin):
    """Stores each response envelope into a ContextVar for downstream parsing."""

    def ingress(self, envelope, http_headers, operation):
        _RESPONSE_ENVELOPE.set(envelope)
        return envelope, http_headers


def _build_ssl_context(settings: EnedisSgeSettings) -> ssl.SSLContext:
    """Build the mTLS context from the inline PEM material in settings.

    The client certificate (key + cert) is materialised in short-lived temp
    files because ``ssl.SSLContext.load_cert_chain`` only accepts file paths;
    the files are removed immediately after the context has loaded them in
    memory. The server is validated against the provided CA only (private PKI),
    not the system trust store.
    """
    if not (settings.cert_pem and settings.key_pem and settings.ca_pem):
        raise RuntimeError(
            "Enedis SGE: ENEDIS_SGE_CERT_PEM / KEY_PEM / CA_PEM doivent être "
            "définis pour les appels mTLS directs (hors mode mock)."
        )
    context = ssl.create_default_context(cadata=settings.ca_pem)
    cert_fd, cert_path = tempfile.mkstemp(suffix=".pem")
    key_fd, key_path = tempfile.mkstemp(suffix=".pem")
    try:
        os.write(cert_fd, settings.cert_pem.encode())
        os.write(key_fd, settings.key_pem.encode())
        os.close(cert_fd)
        os.close(key_fd)
        context.load_cert_chain(certfile=cert_path, keyfile=key_path)
    finally:
        os.remove(cert_path)
        os.remove(key_path)
    return context


async def _get_or_build_client(
    cache_key: str, wsdl_path: str, endpoint: str
) -> AsyncClient:
    """Return the cached zeep AsyncClient for a service, building it lazily.

    The client posts directly to ``endpoint`` (overriding the address baked
    into the WSDL) and presents the embedded client certificate during the
    mTLS handshake.
    """
    client = _clients.get(cache_key)
    if client is not None:
        return client
    async with _CLIENT_LOCK:
        client = _clients.get(cache_key)
        if client is not None:
            return client
        settings = get_enedis_sge_settings()
        # Connection settings default to "" so mock-only environments start
        # without them; a real SOAP client cannot be built without them.
        if not (
            settings.base_url
            and settings.login_demandeur
            and settings.login_utilisateur
        ):
            raise RuntimeError(
                "Enedis SGE: ENEDIS_SGE_BASE_URL / LOGIN_DEMANDEUR / "
                "LOGIN_UTILISATEUR doivent être définis pour les appels SGE "
                "réels (hors mode mock)."
            )
        ssl_context = _build_ssl_context(settings)
        httpx_async = httpx.AsyncClient(
            verify=ssl_context,
            timeout=settings.timeout_seconds,
        )
        httpx_sync = httpx.Client(verify=ssl_context)
        transport = AsyncTransport(client=httpx_async, wsdl_client=httpx_sync)
        client = AsyncClient(
            wsdl_path,
            transport=transport,
            plugins=[_CaptureEnvelopePlugin()],
        )
        client.service._binding_options["address"] = endpoint
        _clients[cache_key] = client
    return client


async def get_sge_client() -> AsyncClient:
    """Return the client for ConsultationDonneesTechniquesContractuelles v1.0."""
    settings = get_enedis_sge_settings()
    return await _get_or_build_client(
        "dtc", DTC_WSDL_PATH, settings.consulter_dtc_endpoint
    )


async def get_sge_mesures_client() -> AsyncClient:
    """Return the client for ConsultationMesuresDetaillees v3.0 (ADAM).

    Unlike the DTC service, ADAM does not use the ``tec:entete`` SOAP header:
    the caller identity (``initiateurLogin``) travels in the request body, so
    no default SOAP headers are set on this client.
    """
    settings = get_enedis_sge_settings()
    return await _get_or_build_client(
        "mesures", MESURES_WSDL_PATH, settings.consulter_mesures_endpoint
    )


def get_last_response_envelope():
    """Return the most recent SOAP response envelope for the current task.

    Returns ``None`` if no SGE call has been made in the current context.
    """
    return _RESPONSE_ENVELOPE.get(None)


def reset_client_for_tests() -> None:
    """Test-only helper: drop the cached clients so the next call rebuilds them."""
    _clients.clear()
