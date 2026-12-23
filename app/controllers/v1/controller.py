from fastapi import APIRouter

from app.controllers.v1.routes import (
    admin,
    armoire_eclairage,
    audit,
    authentication,
    batiment,
    carto,
    configuration,
    consentement,
    consommation_eau,
    consommation_eclairage_public,
    consommation_pdl,
    consommation_vehicule,
    declaration_op_enfant,
    demande_acces,
    demande_creation_op,
    dev_data,
    feature_flag,
    health,
    kpi,
    livraison_pdl,
    mcp_authorization,
    mcp_key,
    organisme_public,
    partner_key,
    pdl,
    referentiel,
    site,
    site_consommation,
    user,
    user_op_favorite,
    user_permission,
    user_role,
    user_view_filter,
)


router = APIRouter()

router.include_router(organisme_public.router, tags=["organisme public"])
router.include_router(site.router, tags=["sites"])
router.include_router(batiment.router, tags=["batiments"])
router.include_router(carto.router, tags=["carto"])
router.include_router(pdl.router, tags=["pdls"])
router.include_router(armoire_eclairage.router, tags=["armoires"])
router.include_router(livraison_pdl.router, tags=["livraisons"])
router.include_router(consentement.router, tags=["consentements"])
router.include_router(consommation_pdl.router, tags=["consommations pdl"])
router.include_router(consommation_pdl.site_router, tags=["sites"])
router.include_router(consommation_eau.router, tags=["consommations eau"])
router.include_router(consommation_eau.site_router, tags=["sites"])
router.include_router(livraison_pdl.site_router, tags=["sites"])
router.include_router(site_consommation.router, tags=["sites"])
router.include_router(consommation_vehicule.router, tags=["consommations vehicule"])
router.include_router(
    consommation_eclairage_public.router, tags=["consommations eclairage public"]
)
router.include_router(authentication.router, tags=["authentication"])
router.include_router(user.router, tags=["users"])
router.include_router(user_role.router, tags=["users roles"])
router.include_router(user_permission.router, tags=["users permissions"])
router.include_router(user_op_favorite.router, tags=["users favorites"])
router.include_router(user_view_filter.router, tags=["users view filters"])
router.include_router(demande_acces.router, tags=["demandes acces"])
router.include_router(demande_creation_op.router, tags=["demandes creation op"])
router.include_router(declaration_op_enfant.router, tags=["declarations op enfant"])
router.include_router(kpi.router, tags=["kpis"])
router.include_router(audit.router, tags=["audit"])
router.include_router(admin.router, tags=["admin"])
router.include_router(dev_data.router, tags=["dev-data"])
router.include_router(referentiel.router, tags=["referentiel"])
router.include_router(referentiel.parcelles_router, tags=["referentiel"])
router.include_router(referentiel.adresses_router, tags=["referentiel"])
router.include_router(partner_key.router, tags=["partner keys"])
router.include_router(mcp_key.router, tags=["mcp keys"])
router.include_router(mcp_authorization.router, tags=["mcp oauth"])
router.include_router(health.router, tags=["health"])
router.include_router(configuration.router, tags=["configuration"])
router.include_router(feature_flag.router, tags=["feature flags"])
