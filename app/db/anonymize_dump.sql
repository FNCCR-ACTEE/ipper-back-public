-- Anonymize a throwaway copy of the local database before `make backup-db` dumps it.
--
-- Never run this on a database you want to keep: it deletes every real user. The
-- Makefile plays it on a temporary copy, dumps the copy, then drops it.
--
-- What it does:
-- - users: only the fictitious accounts of users.yaml (@example.org) are kept. Every
--   other user is deleted, the accounts of users.local.yaml included: their roles,
--   favourites, views and keys go with them (ON DELETE CASCADE) and the authorship
--   columns pointing at them (saisie_user_id, processed_by_id…) become NULL
--   (ON DELETE SET NULL). The local database keeps them: only the copy changes.
-- - sessions, demande_acces: emptied (IP, user agents, tokens, contact details).
-- - consentement_collecte: contact details of the signatory and the frozen proof
--   (a snapshot that names the signing user) cleared.
--
-- The dump guard (`deploy_db sanitize --require-anonymized`) then refuses any
-- e-mail address outside @example.org, so a new table holding personal data fails
-- the backup instead of being published.

BEGIN;

DELETE FROM users WHERE email NOT ILIKE '%@example.org';

TRUNCATE sessions, demande_acces;

UPDATE consentement_collecte
SET
    titulaire_courriel = CASE
        WHEN titulaire_courriel IS NULL THEN NULL
        ELSE 'titulaire@example.org'
    END,
    titulaire_telephone = NULL,
    granted_ip = NULL,
    granted_user_agent = NULL,
    preuve = NULL;

COMMIT;
