-- Removes only the request queue, not already confirmed identities.
BEGIN;
DROP FUNCTION IF EXISTS pact_private.review_my_pact_link(uuid,boolean,text,text);
DROP FUNCTION IF EXISTS public.request_my_pact_link(text);
DROP FUNCTION IF EXISTS public.my_pact_link_request();
DROP TABLE IF EXISTS pact_private.my_pact_link_requests;
COMMIT;
