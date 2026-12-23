# MCD — Modèle Conceptuel de Données

> Source of truth: the SQLAlchemy models in `app/models/`.
> An always-up-to-date diagram can be generated with `make generate-schema`
> (outputs `docs/db/schema.svg` / `docs/db/schema.png`) or retrieved via
> `GET /api/v1/admin/schema-diagram`.

```mermaid

erDiagram
    adresse {
        string cle_interop_ban PK
        int numero
        string rep
        string nom_voie
        string code_postal
        string code_insee
        string nom_commune
        string nom_ld
        geometry(Point) position
        timestamp created_at
        timestamp updated_at
    }

    users {
        uuid id PK
        string nom
        string prenom
        string email UK
        string proconnect_siret
        string api_entreprise_nom
        string api_entreprise_statut
        bool is_active
        bool is_pending
        timestamp cgu_accepted_at
        int nombre_connexions
        jsonb preferences
        timestamp created_at
        timestamp updated_at
    }

    sessions {
        uuid id PK
        uuid user_id FK "=> users"
        text app_token
        text proconnect_id_token
        timestamp issued_at
        timestamp expires_at
        text refresh_token_hash
        timestamp refresh_expires_at
        text proconnect_refresh_token
        string ip
        string user_agent
        string device
        string os
        string browser
        bool is_active
        timestamp created_at
        timestamp updated_at
    }

    sessions }o--|| users : ""

    user_email_envoi {
        uuid id PK
        uuid user_id FK "=> users"
        int template_id "template Brevo, unique par user"
        timestamp sent_at
        timestamp created_at
        timestamp updated_at
    }

    user_email_envoi }o--|| users : ""

    user_op_favorite {
        uuid user_id PK "FK => users"
        string op_id PK "FK => organisme_public"
        timestamp created_at
        timestamp updated_at
    }

    user_op_favorite }o--|| users : ""
    user_op_favorite }o--|| organisme_public : ""

    user_op_role {
        uuid id PK
        uuid user_id FK "=> users"
        string op_id FK "=> organisme_public (nullable)"
        enum role "reader/editor/.../ipper_admin"
        bool is_inherited
        timestamp created_at
        timestamp updated_at
    }

    user_op_role }o--|| users : ""
    user_op_role }o--o| organisme_public : ""

    user_view_filter {
        uuid id PK
        string name
        string icon
        uuid user_id FK "=> users"
        string op_id FK "=> organisme_public"
        jsonb filters
        int position
        boolean is_hidden
        timestamp created_at
        timestamp updated_at
    }

    user_view_filter }o--|| users : ""
    user_view_filter }o--|| organisme_public : ""

    demande_acces {
        uuid id PK
        uuid user_id FK "=> users"
        string op_id FK "=> organisme_public"
        enum status
        string contact_prenom
        string contact_nom
        string contact_email
        text justification
        enum assigned_role
        uuid processed_by_id FK "=> users"
        timestamp processed_at
        text refusal_reason
        timestamp notified_at "NULL = recap email pending"
        timestamp created_at
        timestamp updated_at
    }

    demande_acces }o--|| users : ""
    demande_acces }o--|| organisme_public : ""

    admin_proposition {
        uuid id PK
        string op_id FK "=> organisme_public"
        uuid proposed_by_id FK "=> users"
        string email
        timestamp created_at "date of the proposition"
        timestamp updated_at
    }

    admin_proposition }o--o| users : ""
    admin_proposition }o--|| organisme_public : ""

    declaration_op_enfant {
        uuid id PK
        string op_id FK "=> organisme_public"
        jsonb enfants_actuels
        jsonb enfants_cibles
        enum status
        string source
        uuid declared_by_id FK "=> users"
        timestamp declared_at
        uuid processed_by_id FK "=> users"
        timestamp processed_at
        string verification_status "NULL = ligne antérieure à la file de vérification, hors file"
        uuid verified_by_id FK "=> users"
        timestamp verified_at
        text expediteur "import IPPER hors plateforme (IS-2005), NULL sinon"
        text commentaire "import IPPER hors plateforme (IS-2005), NULL sinon"
        text fichier_nom "import IPPER hors plateforme (IS-2005), NULL sinon"
        jsonb controle_fichier "résultat du contrôle IS-1922, NULL sinon"
        timestamp created_at
        timestamp updated_at
    }
    declaration_op_enfant }o--|| organisme_public : ""
    declaration_op_enfant }o--o| users : "declared_by"
    declaration_op_enfant }o--o| users : "verified_by"

    demande_creation_op {
        uuid id PK
        string siren "no FK: OP not referenced yet"
        text nom
        string source "web_service"
        enum status "pending/accepted/refused"
        uuid requested_by_id FK "=> users"
        uuid processed_by_id FK "=> users"
        timestamp processed_at
        text refusal_reason
        string created_op_id FK "=> organisme_public"
        timestamp created_at
        timestamp updated_at
    }
    demande_creation_op }o--o| users : "requested_by"
    demande_creation_op }o--o| organisme_public : "created_op"

    consentement_collecte {
        uuid id PK
        string op_id FK "=> organisme_public"
        enum provider
        enum status "active/revoked/expired"
        uuid granted_by_id FK "=> users"
        timestamp granted_at
        timestamp revoked_at
        uuid revoked_by_id FK "=> users"
        uuid revoke_requested_by_id FK "=> users"
        string titulaire_raison_sociale "requis pour GRDF"
        string titulaire_courriel "requis pour GRDF"
        string titulaire_telephone
        date date_debut
        date date_fin
        timestamp expiry_reminder_sent_at "rappel avant échéance envoyé"
        inet granted_ip "preuve"
        text granted_user_agent "preuve"
        string texte_consentement_version
        jsonb preuve "trace figée à la signature, source du PDF de preuve (aucun fichier stocké)"
        timestamp created_at
        timestamp updated_at
    }

    consentement_collecte }o--|| organisme_public : ""
    consentement_collecte }o--o| users : "granted_by"

    grdf_droit_acces {
        uuid id PK
        uuid pdl_id FK "=> pdl"
        uuid consentement_id FK "=> consentement_collecte"
        string id_droit_acces "id GRDF, NULL si échec"
        enum etat "a_valider/active/a_reverifier/refusee/revoquee/obsolete, NULL si échec"
        string role_tiers
        string code_postal
        enum statut_controle_preuve "en_attente/en_cours_de_verification/verifiee_ok/verifiee_ko"
        date date_limite_transmission_preuve
        timestamp preuve_transmise_at
        jsonb preuve_alertes
        date date_debut
        date date_fin
        date date_debut_perimetre_conso
        date date_fin_perimetre_conso
        boolean a_perimetre_contractuelles
        boolean a_perimetre_techniques
        boolean a_perimetre_informatives
        boolean a_perimetre_publiees
        string last_code_statut
        text last_message
        string source_revocation
        string source_obsolescence
        string source_refus
        timestamp declared_at
        timestamp synced_at
        timestamp created_at
        timestamp updated_at
    }

    grdf_droit_acces }o--|| pdl : "un droit vivant max"
    grdf_droit_acces }o--|| consentement_collecte : ""

    organisme_public {
        string id PK
        string nom
        enum type_op "COMMUNE/DEPARTEMENT/..."
        string source "demande_utilisateur / NULL"
        geometry(MultiPolygon) emprise
        array bbox
        timestamp created_at
        timestamp updated_at
    }

    organisme_public_parents {
        string child_id PK "FK => organisme_public"
        string parent_id PK "FK => organisme_public"
        timestamp created_at
        timestamp updated_at
    }

    organisme_public ||--o{ organisme_public_parents : "child"
    organisme_public ||--o{ organisme_public_parents : "parent"

    site {
        uuid id PK
        string op_id FK "=> organisme_public"
        string id_bdnb
        string nom
        bool est_verifie
        bool est_incomplet "Cached"
        bool est_non_localise "Cached"
        float surface_plancher
        float surface_totale "Cached"
        int surfaces_manquantes "Cached"
        string niveau_hpe "Cached"
        usage_enum usage_principal
        geometry(MultiPolygon) emprise
        string adresse_principale_id FK "=> adresse"
        string adresse_label_import
        string code_postal_import
        string nom_commune_import
        string parcelles_import
        string adresse_manuelle
        string station_meteo_id FK "=> station_meteo, Cached"
        int altitude_m "Cached"
        timestamp station_affectee_at "Cached"
        string motif_ajustement "Cached"
        timestamp created_at
        timestamp updated_at
    }

    organisme_public ||--o{ site : ""
    site }o--o| adresse : ""
    site }o--o| station_meteo : ""

    site_parcelle {
        uuid site_id PK "FK => site"
        string reference_cadastrale PK
        timestamp created_at
        timestamp updated_at
    }

    site ||--o{ site_parcelle : ""

    batiment {
        uuid id PK
        uuid site_id FK "=> site"
        string id_bdnb
        string id_metier
        string nom
        usage_enum usage_principal
        int annee_construction
        string siren_proprietaire
        string siren_occupant
        bool est_occupation_totale
        float surface_plancher
        string source_surface_plancher
        float surface_chauffee
        float surface_refroidie
        bool est_chauffe_refroidi
        geometry(MultiPolygon) emprise
        string adresse_principale_id FK "=> adresse"
        string adresse_label_import
        string code_postal_import
        string nom_commune_import
        string rnbs_import
        string adresse_manuelle
        enum niveau_hpe "non_renseigne/non_atteint/en_cours/atteint"
        string reference_audit
        date date_realisation_audit
        date date_envisagee_atteinte_hpe
        date date_atteinte_hpe
        timestamp created_at
        timestamp updated_at
    }

    site ||--o{ batiment : ""
    batiment }o--o| adresse : ""

    batiment_rnb {
        uuid batiment_id PK "FK => batiment"
        string rnb_id PK
        timestamp created_at
        timestamp updated_at
    }

    batiment ||--o{ batiment_rnb : ""

    pdl {
        uuid id PK
        string op_id FK "=> organisme_public"
        enum energy_class
        enum type_energie
        string pdl_identifier
        string custom_identifier
        enum mandat_status
        enum source "utilisateur/..."
        geometry(Point) position
        text description
        string identifiant_contrat
        string fournisseur
        string distributeur "backend-computed, never user-editable"
        timestamp distributeur_verifie_at
        date date_debut_contrat
        date date_fin_contrat
        enum unit
        string distributeur "enedis / NULL"
        timestamp distributeur_verifie_at
        string marque_modele "Network PDLs only"
        date date_mise_en_service "Network PDLs only"
        enum type_rattachement "sites_batiments / armoire_eclairage"
        uuid armoire_id FK "=> armoire_eclairage, unique (V1), SET NULL"
        timestamp created_at
        timestamp updated_at
    }

    organisme_public ||--o{ pdl : ""

    armoire_eclairage {
        uuid id PK
        string op_id FK "=> organisme_public"
        text nom "nom ou adresse obligatoire"
        string adresse_principale_id FK "=> adresse (BAN), RESTRICT"
        timestamp created_at
        timestamp updated_at
    }

    organisme_public ||--o{ armoire_eclairage : ""
    pdl }o--o| armoire_eclairage : "compteur d'éclairage public"
    armoire_eclairage }o--o| adresse : ""

    pdl_electricite {
        uuid id PK "FK => pdl"
        float puissance_souscrite
        string tarif
        bool est_communicant
        string description_equipements
    }

    pdl ||--o| pdl_electricite : ""

    pdl_gaznaturel {
        uuid id PK "FK => pdl"
        float consommation_annuelle_reference
        string profil_consommation
        enum option_tarifaire
        bool est_communicant
        string frequence_releve "6M, 1M, MM, JJ (GRDF)"
        date date_mes "GRDF"
        string matricule_compteur "GRDF"
        timestamptz donnees_ct_synced_at
    }

    pdl ||--o| pdl_gaznaturel : ""

    pdl_rcu_rfu {
        uuid id PK "FK => pdl"
        float puissance_souscrite
        string prestataire_reseau
        string sous_station_associee
    }

    pdl ||--o| pdl_rcu_rfu : ""

    pdl_gaz_hors_reseau {
        uuid id PK "FK => pdl"
        float volume_de_stockage
    }

    pdl ||--o| pdl_gaz_hors_reseau : ""

    pdl_eau {
        uuid id PK "FK => pdl"
        string distributeur_eau "saisi par l'utilisateur (régie, Veolia, Saur…)"
    }

    pdl ||--o| pdl_eau : ""

    distribution_pdl {
        uuid id PK
        uuid pdl_id FK "=> pdl"
        uuid site_id FK "=> site + batiment(id, site_id)"
        uuid batiment_id FK "=> batiment (nullable)"
        float percentage "0-100"
        timestamp created_at
        timestamp updated_at
    }

    distribution_pdl }o--|| pdl : ""
    distribution_pdl }o--|| site : ""
    distribution_pdl }o--o| batiment : ""

    consommation_pdl {
        uuid id PK
        uuid pdl_id FK "=> pdl"
        int annee
        int mois "1-12"
        float consommation "Manual entry"
        float cout
        float consommation_api "API entry"
        enum api_provider
        timestamp api_updated_at
        string api_nature
        enum source_retenue "manuelle/api"
        enum motif
        text motif_precision
        uuid saisie_user_id FK "=> users"
        string saisie_user_name
        timestamp saisie_at
        uuid selection_user_id FK "=> users"
        string selection_user_name
        timestamp selection_at
        enum periodicite "mensuelle/annuelle"
        timestamp created_at
        timestamp updated_at
    }

    pdl ||--o{ consommation_pdl : ""

    consommation_eau {
        uuid id PK
        uuid pdl_id FK "=> pdl"
        int annee
        float volume "m3, one volume per year"
        uuid saisie_user_id FK "=> users"
        string saisie_user_name
        timestamp saisie_at
        timestamp created_at
        timestamp updated_at
    }

    pdl ||--o{ consommation_eau : ""

    station_meteo {
        string numero_poste PK "NUM_POSTE Meteo-France"
        string nom_annexe
        string nom_meteo_france
        string zone_climatique
        string com_part
        int altitude_m
        geometry(Point) position
        string version_arrete
        enum origine "annexe_iii/repli"
        date date_active_depuis
        date date_active_jusqua
        bool est_remplacee
        string remplacee_par_id FK "=> station_meteo"
        enum statut_normale "complete/partielle/insuffisante"
        timestamp verifiee_at
        timestamp created_at
        timestamp updated_at
    }

    station_meteo }o--o| station_meteo : "remplacee_par"

    station_meteo_departement {
        string station_meteo_id PK "FK => station_meteo"
        string departement PK
        timestamp created_at
        timestamp updated_at
    }

    station_meteo ||--o{ station_meteo_departement : ""

    commune_littorale {
        string code_insee PK
        string nom_commune
        enum classement "Mer/Estuaire/Lac"
        string motif
        timestamp created_at
        timestamp updated_at
    }

    organisme_exclu {
        string siren PK
        string nom
        enum categorie "service_etat/operateur_etat"
        timestamp created_at
        timestamp updated_at
    }

    dju_normale {
        string station_meteo_id PK "FK => station_meteo"
        int mois PK "1-12"
        float djch
        float djfr
        string periode_reference
        int nombre_annees
        timestamp calculee_at
        timestamp created_at
        timestamp updated_at
    }

    station_meteo ||--o{ dju_normale : ""

    dju_mensuel {
        string station_meteo_id PK "FK => station_meteo"
        int annee PK
        int mois PK "1-12"
        float djch
        float djfr
        int nombre_jours
        bool est_complet
        string source_fichier
        timestamp calcule_at
        timestamp created_at
        timestamp updated_at
    }

    station_meteo ||--o{ dju_mensuel : ""

    ajustement_climatique {
        uuid id PK
        uuid site_id FK "=> site"
        int annee
        int mois "1-12, NULL = annee entiere"
        string station_meteo_id FK "=> station_meteo"
        float djch_reel
        float djch_normale
        float djfr_reel
        float djfr_normale
        float ecart_chauffage
        float ecart_refroidissement
        float part_chauffage
        float part_refroidissement
        float part_surface_chauffee
        float part_surface_refroidie
        float facteur
        enum methode "calcul_dju/operat_import"
        bool est_complet
        string version_coefficients
        timestamp calcule_at
        timestamp created_at
        timestamp updated_at
    }

    site ||--o{ ajustement_climatique : ""
    ajustement_climatique }o--o| station_meteo : ""

    livraison_pdl {
        uuid id PK
        uuid pdl_id FK "=> pdl"
        date date_livraison
        float quantite_livree
        enum unit
        float cout
        float stock_avant_livraison
        enum source "manuelle"
        uuid saisie_user_id FK "=> users"
        string saisie_user_name
        timestamp saisie_at
        timestamp created_at
        timestamp updated_at
    }

    pdl ||--o{ livraison_pdl : ""
    livraison_pdl }o--o| users : "saisie_user"

    pdl_sync_state {
        uuid id PK
        uuid pdl_id FK "=> pdl"
        enum provider
        timestamp last_attempt_at
        timestamp last_success_at
        text last_error
        string last_sge_code
        date last_window_debut_date
        date last_window_fin_date
        timestamp backfill_completed_at
        string readings_source
        timestamp created_at
        timestamp updated_at
    }
    pdl ||--o{ pdl_sync_state : ""

    consommation_vehicule {
        uuid id PK
        string op_id FK "=> organisme_public"
        int annee
        float essence_valeur
        enum essence_unit
        int essence_nombre_vehicules
        float essence_kwh
        float diesel_valeur
        enum diesel_unit
        int diesel_nombre_vehicules
        float diesel_kwh
        float gaz_valeur
        enum gaz_unit
        int gaz_nombre_vehicules
        float gaz_kwh
        float electrique_valeur
        enum electrique_unit
        int electrique_nombre_vehicules
        float electrique_kwh
        float consommation_kwh_totale
        timestamp created_at
        timestamp updated_at
    }

    organisme_public ||--o{ consommation_vehicule : ""

    consommation_eclairage_public {
        uuid id PK
        string op_id FK "=> organisme_public"
        int annee
        int nombre_points_lumineux
        float donnee_points_lumineux
        timestamp created_at
        timestamp updated_at
    }

    organisme_public ||--o{ consommation_eclairage_public : ""

    partner {
        uuid id PK
        string name
        string commentaire
        string owner_op_id FK "=> organisme_public (nullable = cle interne)"
        string key_prefix
        string key_hash
        uuid created_by_user_id FK "=> users"
        uuid revoked_by_user_id FK "=> users"
        timestamp expires_at
        timestamp revoked_at
        timestamp last_used_at
        timestamp expiry_reminder_sent_at
        int rate_limit_per_min
        timestamp created_at
        timestamp updated_at
    }

    partner }o--o| users : "created_by"
    partner }o--o| organisme_public : "owner_op"

    partner_op_scope {
        uuid id PK
        uuid partner_id FK "=> partner"
        string op_id FK "=> organisme_public (nullable)"
        string scope
    }

    partner ||--o{ partner_op_scope : ""
    partner_op_scope }o--o| organisme_public : ""

    partner_rate_limit_window {
        uuid partner_id PK, FK "=> partner"
        timestamp window_started_at PK "minute UTC"
        int count "requêtes de la clé dans la minute"
    }

    partner ||--o{ partner_rate_limit_window : "rate limit"

    user_mcp_key {
        uuid id PK
        uuid user_id FK "=> users"
        string name
        string key_prefix
        string key_hash
        uuid revoked_by_user_id FK "=> users"
        timestamp expires_at
        timestamp revoked_at
        timestamp last_used_at
        timestamp created_at
        timestamp updated_at
    }

    users ||--o{ user_mcp_key : "owns"

    user_mcp_authorization {
        uuid id PK
        uuid user_id FK "=> users"
        string client_id "OAuth client (assistant)"
        string client_name
        string scopes "lecture, ecriture"
        uuid revoked_by_user_id FK "=> users"
        timestamp last_authorized_at
        timestamp last_used_at
        timestamp revoked_at
        timestamp reauthorized_at "tokens issued before are refused"
        timestamp created_at
        timestamp updated_at
    }

    users ||--o{ user_mcp_authorization : "authorizes"

    mcp_oauth_kv {
        string collection PK "collection FastMCP (clients, transactions, jetons...)"
        string key PK "clé dans la collection"
        jsonb value "valeur chiffrée (Fernet) fournie par le proxy OAuth"
        timestamp expires_at "NULL si permanente"
        timestamp created_at
        timestamp updated_at
    }

    audit_activity {
        uuid id PK
        uuid user_id "No FK (logs kept after user deletion)"
        string user_name
        string source "ui, mcp, partner, system"
        enum action "CREATE/UPDATE/DELETE"
        string entity_type "site, batiment, pdl, etc."
        uuid entity_id
        string entity_name
        text description
        string parent_entity_type
        uuid parent_entity_id
        string parent_entity_name
        jsonb old_values
        jsonb new_values
        text reason
        uuid request_id
        string op_id
        string op_name
        timestamp created_at
        timestamp updated_at
    }

    users ||--o{ audit_activity : "tracks actions"

    audit_http_log {
        uuid id PK
        uuid user_id "No FK"
        string user_name
        uuid partner_key_id
        string method "GET, POST, PATCH, DELETE"
        text path
        text query_params
        jsonb request_body
        int status_code
        jsonb response_body
        int duration_ms
        string ip_address
        text user_agent
        timestamp created_at
        timestamp updated_at
    }

    users ||--o{ audit_http_log : "tracks requests"

    audit_mcp_call {
        uuid id PK
        uuid user_id "No FK"
        string user_name
        uuid mcp_key_id
        string oauth_client_id
        string tool_name
        jsonb arguments
        string status "success, error"
        text error_message
        int duration_ms
        string protocol_version
        uuid request_id
        timestamp created_at
        timestamp updated_at
    }

    users ||--o{ audit_mcp_call : "tracks MCP tool calls"

    audit_sql_log {
        uuid id PK
        uuid request_id
        uuid user_id "No FK"
        text statement "SQL query"
        jsonb parameters
        string operation "INSERT, UPDATE, DELETE"
        string table_name
        float duration_ms
        int rows_affected
        string connection_info
        timestamp created_at
        timestamp updated_at
    }

    users ||--o{ audit_sql_log : "tracks queries"

    admin_task_run {
        uuid id PK
        bigint procrastinate_job_id
        string task_name
        enum status
        uuid triggered_by_id FK "=> users"
        string triggered_by_name
        jsonb result
        text error
        timestamp started_at
        timestamp finished_at
        timestamp created_at
        timestamp updated_at
    }

    feature_flag {
        string name PK "identifiant partagé avec le front (camelCase)"
        boolean is_enabled
        string updated_by_name
        timestamp created_at
        timestamp updated_at
    }

    admin_task_run }o--o| users : "triggered_by"

    data_diff {
        bigint id PK
        timestamp batch_id "Batch équipe data (identifiant, jamais ordonnanceur)"
        uuid diff_id UK "Événement amont : un batch renvoyé est sans effet"
        string table_name
        string diff_type "insert/update/delete"
        text_array changed_columns "Indicatif : les clés de new font foi"
        jsonb diff_payload "{key, new, old} ; NULL après purge"
        timestamp source_updated_at
        string status "pending/processing/processed/skipped"
        text last_error
        string skip_reason
        timestamp processed_at
        timestamp created_at
        timestamp updated_at
    }

    %% Référentiel géographique : copie des données de référence (RNB, BAN,
    %% BDNB, cadastre), sans horodatage d'audit et sans clé étrangère vers les
    %% tables applicatives — le jeu de données est remplacé en bloc.
    referentiel_rnb {
        string rnb_id PK
        geometry(MultiPolygon) emprise
        geometry(Point) position
        text_array cle_interop_ban "Clés BAN du bâtiment"
        int hauteur "Hauteur du bâtiment en centimètres"
    }

    referentiel_adresse {
        string cle_interop_ban PK
        int numero
        text rep
        text nom_voie
        text code_postal
        text code_insee
        text nom_commune
        text nom_ld
        geometry(Point) position "NULL si la BAN n'a pas de coordonnée"
    }

    referentiel_adresse_bdnb {
        string cle_interop_ban PK
        int numero
        text rep
        text nom_voie
        text code_postal
        text code_insee
        text nom_commune
        text nom_ld
        float lon "WGS 84 ; NULL si pas de coordonnée"
        float lat "WGS 84 ; NULL si pas de coordonnée"
    }

    referentiel_parcelle {
        string reference_cadastrale PK
        geometry(MultiPolygon) emprise "NULL si le contour est inconnu"
    }
```
