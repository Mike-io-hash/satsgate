BEGIN TRANSACTION;
CREATE TABLE api_keys (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              client_id INTEGER NOT NULL,
              key_hash TEXT NOT NULL UNIQUE,
              key_prefix TEXT NOT NULL,
              label TEXT NOT NULL,
              scope TEXT NOT NULL,
              resource_prefix TEXT,
              created_at INTEGER NOT NULL,
              last_used_at INTEGER,
              revoked_at INTEGER, project_id INTEGER,
              FOREIGN KEY(client_id) REFERENCES clients(id)
            );
INSERT INTO "api_keys" VALUES(1,1,'48898f689db2101cffe17dc3d86cdcf3863d2549563990e53df8cf7f01435a98','sgp_kJc1','project:freight-api','project',NULL,1798029912,NULL,NULL,1);
INSERT INTO "api_keys" VALUES(2,1,'9e6bc9942b34000f2282d7d5b2ae492f8f35521970577ee3d55613ee9169f1b7','sgr_Ac-6','reader','paywall',NULL,1798029912,NULL,NULL,NULL);
CREATE TABLE client_quota (
          client_id INTEGER NOT NULL,
          period_utc TEXT NOT NULL,
          bucket_id TEXT NOT NULL,
          used_unlocks INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY (client_id, period_utc)
        );
CREATE TABLE client_webhooks (
          client_id INTEGER PRIMARY KEY,
          url TEXT NOT NULL,
          secret_enc TEXT NOT NULL,
          secret_prefix TEXT NOT NULL,
          enabled INTEGER NOT NULL,
          generation INTEGER NOT NULL,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL,
          disabled_reason TEXT,
          FOREIGN KEY(client_id) REFERENCES clients(id)
        );
CREATE TABLE clients (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              api_key_hash TEXT NOT NULL UNIQUE,
              credits INTEGER NOT NULL DEFAULT 0,
              created_at INTEGER NOT NULL
            , payee_lightning_address TEXT, payee_evm_address TEXT, payee_evm_verified_at INTEGER, payee_evm_message TEXT, payee_evm_signature TEXT, payee_evm_pending_message TEXT, payee_evm_pending_expires INTEGER, payee_evm_connect_hash TEXT, payee_evm_connect_expires INTEGER, payee_evm_kind TEXT, alert_email TEXT, alert_email_confirmed_at INTEGER, alert_email_pending TEXT, alert_email_pending_hash TEXT, alert_email_pending_expires INTEGER, suspended_at INTEGER, suspend_reason TEXT, payee_flagged_at INTEGER, balance_msat INTEGER NOT NULL DEFAULT 0 CHECK (balance_msat >= 0), low_notified_at INTEGER, zero_notified_at INTEGER, low_rearm INTEGER NOT NULL DEFAULT 1, zero_rearm INTEGER NOT NULL DEFAULT 1);
INSERT INTO "clients" VALUES(1,'347d1789015016ce449f1b3164a9acf866a22f7ad685835ddb89ad9e9c37fba5',0,1798029912,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,0,NULL,NULL,1,1);
CREATE TABLE credit_migration (
          id INTEGER PRIMARY KEY CHECK (id = 1),
          factor INTEGER NOT NULL,
          ran_at INTEGER,
          checksum TEXT,
          completed INTEGER NOT NULL DEFAULT 0
        );
CREATE TABLE email_outbox (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          client_id INTEGER NOT NULL,
          kind TEXT NOT NULL,
          to_email TEXT,
          to_hash TEXT NOT NULL,
          params_json TEXT NOT NULL,
          status TEXT NOT NULL,
          attempts INTEGER NOT NULL DEFAULT 0,
          next_attempt_at INTEGER NOT NULL,
          created_at INTEGER NOT NULL,
          sent_at INTEGER,
          last_status INTEGER,
          FOREIGN KEY(client_id) REFERENCES clients(id)
        );
CREATE TABLE gate_receipts (
          rid TEXT PRIMARY KEY,
          payment_hash TEXT NOT NULL UNIQUE,
          site_id INTEGER NOT NULL,
          client_id INTEGER NOT NULL,
          path TEXT NOT NULL,
          rail TEXT NOT NULL,
          amount_sats INTEGER,
          amount_usd_atomic INTEGER,
          network TEXT,
          uses INTEGER NOT NULL,
          iat INTEGER NOT NULL,
          exp INTEGER NOT NULL,
          kid TEXT NOT NULL,
          charged INTEGER NOT NULL,
          signature_sha256 TEXT,
          settled_at INTEGER,
          FOREIGN KEY(site_id) REFERENCES sites(id),
          FOREIGN KEY(client_id) REFERENCES clients(id)
        );
CREATE TABLE ledger (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              client_id INTEGER NOT NULL,
              delta_credits INTEGER NOT NULL,
              reason TEXT NOT NULL,
              ref TEXT,
              created_at INTEGER NOT NULL, api_key_id INTEGER, resource TEXT, network TEXT, amount_usd_atomic INTEGER, delta_msat INTEGER NOT NULL DEFAULT 0, project_id INTEGER,
              FOREIGN KEY(client_id) REFERENCES clients(id)
            );
INSERT INTO "ledger" VALUES(1,1,0,'client_created',NULL,1798029912,NULL,NULL,NULL,NULL,0,NULL);
CREATE TABLE origin_check_attempts (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          site_id INTEGER NOT NULL,
          created_at INTEGER NOT NULL
        );
CREATE TABLE payee_blocked_addresses (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          client_id INTEGER NOT NULL,
          address TEXT NOT NULL,
          blocked_at INTEGER NOT NULL,
          source TEXT NOT NULL,
          unblocked_at INTEGER,
          UNIQUE (client_id, address),
          FOREIGN KEY(client_id) REFERENCES clients(id)
        );
CREATE TABLE payee_flag_events (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          client_id INTEGER NOT NULL,
          address_short TEXT,
          action TEXT NOT NULL,
          source TEXT NOT NULL,
          reason TEXT,
          created_at INTEGER NOT NULL,
          FOREIGN KEY(client_id) REFERENCES clients(id)
        );
CREATE TABLE payment_offers (
          id TEXT PRIMARY KEY,
          client_id INTEGER NOT NULL,
          resource TEXT NOT NULL,
          api_key_id INTEGER,
          price_currency TEXT NOT NULL,
          amount_sats INTEGER,
          amount_usd_atomic INTEGER,
          rate_num INTEGER,
          rate_den INTEGER,
          rate_fetched_at INTEGER,
          expires_at INTEGER NOT NULL,
          max_uses INTEGER,
          access_seconds INTEGER,
          payment_hash TEXT UNIQUE,
          scheme TEXT,
          network TEXT,
          asset TEXT,
          pay_to TEXT,
          requirements_json TEXT,
          buyer_ip_hash TEXT,
          created_at INTEGER NOT NULL, resource_url TEXT, grant_credits INTEGER, satsgate_fee_msat INTEGER, grant_msat INTEGER, accounting_source TEXT,
          FOREIGN KEY(client_id) REFERENCES clients(id)
        );
CREATE TABLE paywall_challenges (
              payment_hash TEXT PRIMARY KEY,
              client_id INTEGER NOT NULL,
              invoice TEXT NOT NULL,
              amount_sats INTEGER NOT NULL,
              payee TEXT,
              resource TEXT NOT NULL,
              verify_url TEXT,
              created_at INTEGER NOT NULL,
              expires_at INTEGER NOT NULL, api_key_id INTEGER, max_uses INTEGER, access_seconds INTEGER, uses_consumed INTEGER NOT NULL DEFAULT 0, settled_at INTEGER, access_until INTEGER, buyer_ip_hash TEXT, satsgate_fee_msat INTEGER, fee_rail TEXT, accounting_source TEXT, accounting_rate_num INTEGER, accounting_rate_den INTEGER, accounting_as_of INTEGER, quota_reserved INTEGER NOT NULL DEFAULT 0, test_mode INTEGER NOT NULL DEFAULT 0, project_id INTEGER,
              FOREIGN KEY(client_id) REFERENCES clients(id)
            );
CREATE TABLE project_daily (
            client_id INTEGER NOT NULL,
            day_utc TEXT NOT NULL,
            n INTEGER NOT NULL,
            PRIMARY KEY (client_id, day_utc)
        );
INSERT INTO "project_daily" VALUES(1,'2026-12-23',1);
CREATE TABLE project_usage (
            project_id INTEGER NOT NULL,
            period_utc TEXT NOT NULL,
            free_unlocks INTEGER NOT NULL DEFAULT 0,
            paid_unlocks INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (project_id, period_utc)
        );
CREATE TABLE projects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER NOT NULL REFERENCES clients(id),
            name TEXT NOT NULL,
            payee_lightning_address TEXT,
            payee_evm_address TEXT,
            payee_evm_verified_at INTEGER,
            payee_evm_kind TEXT,
            payee_evm_message TEXT,
            payee_evm_signature TEXT,
            payee_evm_pending_message TEXT,
            payee_evm_pending_expires INTEGER,
            payee_evm_connect_hash TEXT,
            payee_evm_connect_expires INTEGER,
            created_at INTEGER NOT NULL,
            deleted_at INTEGER
        );
INSERT INTO "projects" VALUES(1,1,'freight-api',NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,1798029912,NULL);
CREATE TABLE quota_buckets (
          bucket_id TEXT NOT NULL,
          period_utc TEXT NOT NULL,
          used_unlocks INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY (bucket_id, period_utc)
        );
CREATE TABLE quota_reservations (
          payment_hash TEXT PRIMARY KEY,
          client_id INTEGER NOT NULL,
          bucket_id TEXT NOT NULL,
          period_utc TEXT NOT NULL,
          created_at INTEGER NOT NULL
        );
CREATE TABLE referral_codes (
          client_id INTEGER PRIMARY KEY,
          code TEXT NOT NULL UNIQUE,
          created_at INTEGER NOT NULL,
          FOREIGN KEY(client_id) REFERENCES clients(id)
        );
CREATE TABLE referrals (
          referred_client_id INTEGER PRIMARY KEY,
          referrer_client_id INTEGER NOT NULL,
          attached_at INTEGER NOT NULL,
          attached_via TEXT NOT NULL,
          first_topup_ref TEXT,
          first_topup_at INTEGER,
          principal_sats INTEGER,
          reward_msat INTEGER,
          referred_status TEXT,
          referred_reason TEXT,
          referrer_status TEXT,
          referrer_reason TEXT,
          referrer_due_until INTEGER,
          updated_at INTEGER NOT NULL, next_check_at INTEGER,
          FOREIGN KEY(referred_client_id) REFERENCES clients(id),
          FOREIGN KEY(referrer_client_id) REFERENCES clients(id)
        );
CREATE TABLE region_block_events (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          created_at INTEGER NOT NULL,
          side TEXT NOT NULL,
          reason TEXT NOT NULL,
          country TEXT,
          surface TEXT NOT NULL,
          client_id INTEGER,
          ip_hash TEXT
        );
CREATE TABLE schema_migrations (
          name TEXT PRIMARY KEY,
          applied_at INTEGER NOT NULL,
          detail_json TEXT
        );
CREATE TABLE signup_daily (
          scope TEXT NOT NULL,
          day_utc TEXT NOT NULL,
          n INTEGER NOT NULL,
          PRIMARY KEY (scope, day_utc)
        );
CREATE TABLE site_routes (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              site_id INTEGER NOT NULL,
              path_pattern TEXT NOT NULL,
              price_sats INTEGER,
              price_currency TEXT NOT NULL DEFAULT 'sats',
              price_usd_atomic INTEGER,
              max_uses INTEGER,
              access_seconds INTEGER,
              created_at INTEGER NOT NULL,
              updated_at INTEGER NOT NULL,
              UNIQUE(site_id, path_pattern),
              FOREIGN KEY(site_id) REFERENCES sites(id) ON DELETE CASCADE
            );
CREATE TABLE sites (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              client_id INTEGER NOT NULL,
              slug TEXT NOT NULL UNIQUE,
              display_name TEXT NOT NULL,
              description TEXT,
              origin_url TEXT NOT NULL,
              status TEXT NOT NULL,
              listed INTEGER NOT NULL DEFAULT 0,
              origin_secret_ciphertext TEXT NOT NULL,
              secret_fingerprint TEXT NOT NULL,
              created_at INTEGER NOT NULL,
              updated_at INTEGER NOT NULL,
              approved_at INTEGER, rail_lightning INTEGER NOT NULL DEFAULT 1, rail_x402 INTEGER NOT NULL DEFAULT 0, x402_mode TEXT NOT NULL DEFAULT '', x402_paused_at INTEGER, origin_verified_at INTEGER, terms_version TEXT, terms_accepted_at INTEGER, project_id INTEGER,
              FOREIGN KEY(client_id) REFERENCES clients(id)
            );
CREATE TABLE terms_acceptances (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          client_id INTEGER NOT NULL,
          terms_version TEXT NOT NULL,
          accepted_at INTEGER NOT NULL,
          via TEXT NOT NULL,
          FOREIGN KEY(client_id) REFERENCES clients(id)
        );
CREATE TABLE ticket_challenges (
              payment_hash TEXT PRIMARY KEY,
              invoice TEXT NOT NULL,
              amount_sats INTEGER NOT NULL,
              payee TEXT,
              resource TEXT NOT NULL,
              verify_url TEXT,
              created_at INTEGER NOT NULL,
              expires_at INTEGER NOT NULL,
              settled_at INTEGER
            );
CREATE TABLE topups (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              payment_hash TEXT NOT NULL UNIQUE,
              invoice TEXT NOT NULL,
              sats INTEGER NOT NULL,
              credits INTEGER NOT NULL,
              status TEXT NOT NULL,
              client_id INTEGER,
              created_at INTEGER NOT NULL,
              settled_at INTEGER, verify_url TEXT, requester_ip TEXT, expires_at INTEGER, rail TEXT NOT NULL DEFAULT 'lightning', tx_hash TEXT, amount_usd_atomic INTEGER, network TEXT, bonus_bps INTEGER, rate_source TEXT, rate_value TEXT, rate_as_of INTEGER, delta_msat INTEGER, rate_num INTEGER, rate_den INTEGER, requested_by_project INTEGER,
              FOREIGN KEY(client_id) REFERENCES clients(id)
            );
CREATE TABLE verifications (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              client_id INTEGER NOT NULL,
              payment_hash TEXT NOT NULL,
              resource TEXT,
              created_at INTEGER NOT NULL,
              UNIQUE(client_id, payment_hash),
              FOREIGN KEY(client_id) REFERENCES clients(id)
            );
CREATE TABLE webhook_outbox (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          client_id INTEGER NOT NULL,
          event_id TEXT NOT NULL UNIQUE,
          generation INTEGER NOT NULL,
          kind TEXT NOT NULL,
          body_json TEXT NOT NULL,
          status TEXT NOT NULL,
          attempts INTEGER NOT NULL DEFAULT 0,
          next_attempt_at INTEGER NOT NULL,
          created_at INTEGER NOT NULL,
          sent_at INTEGER,
          last_status INTEGER,
          FOREIGN KEY(client_id) REFERENCES clients(id)
        );
CREATE TABLE x402_authorizations (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          network TEXT NOT NULL,
          asset TEXT NOT NULL,
          payer TEXT NOT NULL,
          nonce TEXT NOT NULL,
          offer_id TEXT NOT NULL,
          value_atomic TEXT NOT NULL,
          pay_to TEXT NOT NULL,
          state TEXT NOT NULL,
          tx_hash TEXT,
          settled_at INTEGER,
          credit_charged INTEGER NOT NULL DEFAULT 0,
          uses_consumed INTEGER NOT NULL DEFAULT 0,
          access_until INTEGER,
          updated_at INTEGER NOT NULL, signature_sha256 TEXT, serve_lease_until INTEGER,
          UNIQUE(network, asset, payer, nonce)
        );
CREATE INDEX idx_ledger_client_id ON ledger(client_id, id);
CREATE INDEX idx_ledger_client_created ON ledger(client_id, created_at);
CREATE INDEX idx_ledger_api_key ON ledger(client_id, api_key_id);
CREATE INDEX idx_topups_client_created ON topups(client_id, created_at);
CREATE INDEX idx_topups_pending_ip ON topups(requester_ip, status);
CREATE INDEX idx_verifications_client_created ON verifications(client_id, created_at);
CREATE INDEX idx_challenges_client_expires ON paywall_challenges(client_id, expires_at);
CREATE INDEX idx_challenges_api_key ON paywall_challenges(api_key_id);
CREATE INDEX idx_challenges_buyer
            ON paywall_challenges(client_id, buyer_ip_hash, created_at)
            ;
CREATE INDEX idx_api_keys_client ON api_keys(client_id, revoked_at);
CREATE INDEX idx_sites_client ON sites(client_id, id);
CREATE INDEX idx_sites_public ON sites(status, listed, slug);
CREATE INDEX idx_site_routes_site ON site_routes(site_id, id);
CREATE INDEX idx_offers_client ON payment_offers(client_id, created_at);
CREATE INDEX idx_offers_buyer ON payment_offers(client_id, buyer_ip_hash, created_at);
CREATE INDEX idx_email_outbox_due ON email_outbox(status, next_attempt_at);
CREATE INDEX idx_email_outbox_client_kind ON email_outbox(client_id, kind, created_at);
CREATE INDEX idx_email_outbox_dest ON email_outbox(to_hash, kind, created_at);
CREATE UNIQUE INDEX idx_topups_tx_hash ON topups(tx_hash) WHERE tx_hash IS NOT NULL;
CREATE INDEX idx_topups_settled ON topups(settled_at, id) WHERE status = 'settled' AND settled_at IS NOT NULL;
CREATE INDEX idx_challenges_buyer_global ON paywall_challenges(buyer_ip_hash, created_at);
CREATE INDEX idx_offers_buyer_global ON payment_offers(buyer_ip_hash, created_at);
CREATE INDEX idx_gate_receipts_site ON gate_receipts(site_id, exp);
CREATE INDEX idx_origin_checks_site ON origin_check_attempts(site_id, created_at);
CREATE INDEX idx_webhook_outbox_due ON webhook_outbox(status, next_attempt_at);
CREATE INDEX idx_webhook_outbox_client ON webhook_outbox(client_id, generation, id);
CREATE INDEX idx_region_block_events_created ON region_block_events(created_at);
CREATE UNIQUE INDEX idx_terms_acceptances_client_version ON terms_acceptances(client_id, terms_version);
CREATE INDEX idx_referrals_referrer ON referrals(referrer_client_id);
CREATE INDEX idx_referrals_referrer_status ON referrals(referrer_status, first_topup_at);
CREATE INDEX idx_referrals_next_check ON referrals(next_check_at) WHERE next_check_at IS NOT NULL;
CREATE INDEX idx_referrals_unchecked ON referrals(referred_client_id) WHERE next_check_at IS NULL AND ((first_topup_ref IS NULL AND COALESCE(referred_status, '') != 'expired') OR (first_topup_ref IS NOT NULL AND (COALESCE(referred_status, '') NOT IN ('rewarded', 'denied', 'expired') OR COALESCE(referrer_status, '') NOT IN ('rewarded', 'denied', 'expired'))));
CREATE UNIQUE INDEX ledger_referral_credit_once
        ON ledger(reason, ref) WHERE reason = 'referral_credit'
        ;
CREATE UNIQUE INDEX idx_projects_client_name_active
            ON projects(client_id, name) WHERE deleted_at IS NULL
        ;
CREATE INDEX idx_projects_client
            ON projects(client_id, deleted_at)
        ;
CREATE INDEX idx_projects_payee_ln
            ON projects(LOWER(payee_lightning_address))
            WHERE deleted_at IS NULL AND payee_lightning_address IS NOT NULL
        ;
CREATE INDEX idx_projects_payee_evm
            ON projects(LOWER(payee_evm_address))
            WHERE deleted_at IS NULL AND payee_evm_address IS NOT NULL AND payee_evm_verified_at IS NOT NULL
        ;
CREATE INDEX idx_api_keys_project ON api_keys(project_id, revoked_at);
CREATE INDEX idx_ledger_project ON ledger(client_id, project_id, created_at);
CREATE INDEX idx_challenges_project ON paywall_challenges(project_id);
CREATE INDEX idx_sites_project ON sites(client_id, project_id);
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('clients',1);
INSERT INTO "sqlite_sequence" VALUES('ledger',1);
INSERT INTO "sqlite_sequence" VALUES('projects',1);
INSERT INTO "sqlite_sequence" VALUES('api_keys',2);
COMMIT;
