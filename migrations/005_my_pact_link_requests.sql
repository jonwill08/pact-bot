-- A player can request a gamertag through their authenticated Discord session.
-- The request never grants identity. Only PactBot's admin-only review command
-- (using the private database connection) may approve it.
BEGIN;

CREATE TABLE IF NOT EXISTS pact_private.my_pact_link_requests (
    user_id uuid PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
    discord_id text NOT NULL UNIQUE,
    request_id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    gamertag text NOT NULL CHECK (length(gamertag) BETWEEN 1 AND 50 AND gamertag = btrim(gamertag) AND gamertag !~ '[[:cntrl:]]'),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','declined')),
    requested_at timestamptz NOT NULL DEFAULT now(),
    reviewed_at timestamptz,
    reviewed_by text
);
ALTER TABLE pact_private.my_pact_link_requests ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON pact_private.my_pact_link_requests FROM PUBLIC, anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION public.my_pact_link_request()
RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = ''
AS $$
    SELECT CASE WHEN auth.uid() IS NULL THEN NULL
    ELSE (
        SELECT jsonb_build_object('gamertag', r.gamertag, 'status', r.status, 'requested_at', r.requested_at)
        FROM pact_private.my_pact_link_requests r
        WHERE r.user_id = auth.uid() AND r.discord_id = pact_private.my_pact_discord_id()
    ) END;
$$;

CREATE OR REPLACE FUNCTION public.request_my_pact_link(p_gamertag text)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
DECLARE
    uid uuid := auth.uid();
    did text := pact_private.my_pact_discord_id();
    tag text := btrim(p_gamertag);
BEGIN
    IF uid IS NULL OR did IS NULL THEN RAISE EXCEPTION 'Discord sign-in required'; END IF;
    IF tag IS NULL OR length(tag) NOT BETWEEN 1 AND 50 OR tag ~ '[[:cntrl:]]' THEN
        RAISE EXCEPTION 'Enter a valid gamertag (1 to 50 characters)';
    END IF;
    -- Serialize against review of this same account and re-check verified state.
    PERFORM 1 FROM pact_private.my_pact_link_requests WHERE user_id = uid FOR UPDATE;
    IF pact_private.my_pact_account_gamertag(did) IS NOT NULL THEN
        RAISE EXCEPTION 'This Discord account already has a verified gamertag';
    END IF;
    INSERT INTO pact_private.my_pact_link_requests(user_id, discord_id, gamertag)
    VALUES(uid, did, tag)
    ON CONFLICT (user_id) DO UPDATE
       SET request_id=gen_random_uuid(), discord_id=EXCLUDED.discord_id,
           gamertag=EXCLUDED.gamertag, status='pending', requested_at=now(),
           reviewed_at=NULL, reviewed_by=NULL
       WHERE pact_private.my_pact_link_requests.status <> 'pending'
          OR pact_private.my_pact_link_requests.gamertag IS DISTINCT FROM EXCLUDED.gamertag
          OR pact_private.my_pact_link_requests.discord_id IS DISTINCT FROM EXCLUDED.discord_id;
    RETURN public.my_pact_link_request();
END;
$$;

-- Called only over PactBot's existing private Postgres connection after checking
-- the interaction's admin permissions and Discord guild membership.
-- Lock the request first and then the state row so approval cannot race edits or
-- overwrite bot writes. A changed request gets a new review ID.
CREATE OR REPLACE FUNCTION pact_private.review_my_pact_link(p_id uuid, p_approve boolean, p_admin text, p_canonical text DEFAULT NULL)
RETURNS text
LANGUAGE plpgsql SET search_path = ''
AS $$
DECLARE
    r pact_private.my_pact_link_requests%ROWTYPE;
    links jsonb;
    tag text;
BEGIN
    SELECT * INTO r FROM pact_private.my_pact_link_requests
    WHERE request_id=p_id AND status='pending' FOR UPDATE;
    IF NOT FOUND THEN RETURN 'not_pending'; END IF;
    IF p_admin IS NULL OR p_admin = '' OR p_approve IS NULL THEN RETURN 'invalid_review'; END IF;
    IF NOT p_approve THEN
        UPDATE pact_private.my_pact_link_requests SET status='declined',reviewed_at=now(),reviewed_by=p_admin WHERE request_id=p_id;
        RETURN 'declined';
    END IF;
    tag := COALESCE(p_canonical,r.gamertag);
    IF lower(tag) <> lower(r.gamertag) OR length(tag) NOT BETWEEN 1 AND 50 OR tag ~ '[[:cntrl:]]' THEN RETURN 'invalid_tag'; END IF;
    IF NOT EXISTS (SELECT 1 FROM auth.identities i WHERE i.user_id=r.user_id AND i.provider='discord' AND i.provider_id=r.discord_id) THEN
        RETURN 'identity_changed';
    END IF;
    SELECT payload INTO links FROM pact_private.bot_state WHERE name='links.json' FOR UPDATE;
    IF NOT FOUND THEN RETURN 'missing_state'; END IF;
    -- Do not displace another player's existing verified or chat link; a
    -- commissioner can correct the underlying conflict before retrying.
    IF EXISTS (SELECT 1 FROM jsonb_each_text(coalesce(links->'verified_by_id','{}'::jsonb)) x
               WHERE (x.key=r.discord_id AND lower(x.value)<>lower(tag)) OR (x.key<>r.discord_id AND lower(x.value)=lower(tag)))
       OR EXISTS (SELECT 1 FROM jsonb_each_text(coalesce(links->'by_id','{}'::jsonb)) x
                  WHERE x.key<>r.discord_id AND lower(x.value)=lower(tag)) THEN
        RETURN 'conflict';
    END IF;
    UPDATE pact_private.bot_state
    SET payload=links || jsonb_build_object(
        'by_id',coalesce(links->'by_id','{}'::jsonb) || jsonb_build_object(r.discord_id,tag),
        'verified_by_id',coalesce(links->'verified_by_id','{}'::jsonb) || jsonb_build_object(r.discord_id,tag)),
        revision=revision+1
    WHERE name='links.json';
    UPDATE pact_private.my_pact_link_requests SET status='approved',gamertag=tag,reviewed_at=now(),reviewed_by=p_admin WHERE request_id=p_id;
    RETURN 'approved';
END;
$$;

REVOKE ALL ON FUNCTION public.my_pact_link_request() FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.request_my_pact_link(text) FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.my_pact_link_request() TO authenticated;
GRANT EXECUTE ON FUNCTION public.request_my_pact_link(text) TO authenticated;
REVOKE ALL ON FUNCTION pact_private.review_my_pact_link(uuid,boolean,text,text) FROM PUBLIC, anon, authenticated, service_role;
COMMIT;
