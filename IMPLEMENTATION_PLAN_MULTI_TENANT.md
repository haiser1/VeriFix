# VeriFix Implementation Plan: Multi-Tenant Workspace, GitHub OAuth Login & 1-Click Connectors

Baca `AGENTS.md` terlebih dahulu. Dokumen ini adalah spesifikasi implementasi menyeluruh untuk meng-upgrade **VeriFix** menjadi arsitektur **Multi-Tenant Workspace (Jalur 2)** dengan autentikasi **Login with GitHub (OAuth2 + HttpOnly JWT Session)** serta konektor 1-klik **GitHub App Installation** dan **Sentry Public Integration**.

## Aturan Eksekusi Wajib
1. **Kerjakan berurutan per fase (`Fase 1` → `Fase 2` → `Fase 3` → `Fase 4`).**
2. **Verification Gate:** Pada akhir setiap fase, jalankan migrasi dan unit test fase tersebut hingga lulus 100% sebelum melanjutkan ke fase berikutnya.
3. **Backward Compatibility:** Pertahankan dukungan fallback `manual_pat` (GitHub) dan `manual_token` (Sentry) agar konfigurasi lama tetap berfungsi.
4. **Strict Tenant Isolation:** Setiap endpoint CRUD dan webhook wajib memfilter data berdasarkan `workspace_id` untuk mencegah kebocoran data lintas tenant (IDOR).

---

## FASE 1: Skema Database Multi-Tenant (`TenantScopedMixin`) & Migrasi

### 1.1 Model Tenant & Mixin (`backend/app/models/tenant.py`)
- **`User` (`users`):**
  - `id` (UUID PK), `github_user_id` (BigInteger, unique, index), `github_username` (String(64)), `email` (String(255), nullable), `avatar_url` (String(512), nullable), `created_at`, `updated_at`.
- **`Workspace` (`workspaces`):**
  - `id` (UUID PK), `name` (String(128)), `slug` (String(128), unique, index), `plan_tier` (String(32), default `"free"`), `owner_id` (UUID FK `users.id`, ondelete `"CASCADE"`), `created_at`, `updated_at`.
- **`WorkspaceMember` (`workspace_members`):**
  - `id` (UUID PK), `workspace_id` (UUID FK `workspaces.id`, ondelete `"CASCADE"`, index), `user_id` (UUID FK `users.id`, ondelete `"CASCADE"`, index), `role` (String(24), default `"owner"` — `"owner" | "admin" | "member"`), `joined_at`, dengan `UniqueConstraint("workspace_id", "user_id")`.
- **`TenantScopedMixin`:**
  ```python
  workspace_id: Mapped[uuid.UUID] = mapped_column(
      Uuid(as_uuid=True),
      ForeignKey("workspaces.id", ondelete="CASCADE"),
      nullable=False,
      index=True,
  )
  ```

### 1.2 Penerapan `workspace_id` pada Seluruh Tabel Tenant-Scoped
- Wariskan `TenantScopedMixin` (`workspace_id` **`NOT NULL`**, indexed, FK `workspaces.id`) pada seluruh tabel berikut:
  1. `Project` (`projects`)
  2. `Incident` (`incidents`) — wajib memiliki `workspace_id` langsung untuk mencegah IDOR dan mempercepat query daftar insiden per workspace tanpa `JOIN` ekstra.
  3. `VCSIntegration` (`vcs_integrations`)
  4. `ObservabilityIntegration` (`observability_integrations`)
  5. `LLMIntegration` (`llm_integrations`)
  6. `NotificationIntegration` (`notification_integrations`)
- Pada `SandboxProfile` (`sandbox_profiles`): tambahkan `workspace_id` sebagai **`NULLABLE`** (`ForeignKey("workspaces.id", ondelete="CASCADE")`, nullable=True, index=True) agar `NULL` berfungsi sebagai preset global dan UUID terisi untuk profil kustom milik workspace.
- *(Catatan: Jangan tambahkan `workspace_id` pada tabel global `users`, tabel akar `workspaces`, tabel internal LangGraph `checkpoints*`, maupun `alembic_version`).*

### 1.3 Kolom Integrasi 1-Klik (`backend/app/models/integrations.py`)
- **`VCSIntegration`:**
  - Tambahkan `auth_mode` (`String(24)`, default `"github_app"` — `"github_app" | "manual_pat"`), `installation_id` (`BigInteger`, unique=True, index=True, nullable=True), `account_login` (`String(128)`, nullable=True), dan `account_type` (`String(32)`, nullable=True — `"User" | "Organization"`).
  - Jadikan `encrypted_token` nullable (`True`) karena mode `"github_app"` memakai token sementara dinamis.
- **`ObservabilityIntegration`:**
  - Tambahkan `auth_mode` (`String(24)`, default `"sentry_app"` — `"sentry_app" | "manual_token"`), `installation_uuid` (`String(64)`, unique=True, index=True, nullable=True), `org_slug` (`String(128)`, nullable=True), `encrypted_refresh_token` (`Text`, nullable=True), dan `token_expires_at` (`DateTime(timezone=True)`, nullable=True).

### 1.4 Config & Migrasi (`backend/app/config.py`, `.env.example`, `migrations.py`)
- Tambahkan environment variables berikut:
  ```env
  JWT_SECRET_KEY="change-me-in-production"
  JWT_EXPIRE_MINUTES=10080
  FRONTEND_URL="http://localhost:3000"

  GITHUB_APP_ID=""
  GITHUB_APP_SLUG=""
  GITHUB_CLIENT_ID=""
  GITHUB_CLIENT_SECRET=""
  GITHUB_PRIVATE_KEY=""

  SENTRY_APP_SLUG=""
  SENTRY_CLIENT_ID=""
  SENTRY_CLIENT_SECRET=""
  ```
- Buat skrip migrasi database yang membuat tabel baru serta melakukan backfill `default` system user dan workspace apabila sudah ada data lama sebelum menerapkan constraint `NOT NULL`.

> **Gate Fase 1:** Pastikan tidak ada circular import pada model SQLAlchemy dan jalankan migrasi database hingga sukses.

---

## FASE 2: GitHub OAuth Login, Session Guards & Isolasi Query Multi-Tenant

### 2.1 Auth Session & Tenant Guards (`backend/app/core/auth.py`)
- Implementasikan pembuatan dan verifikasi JWT session (`HS256`) yang disimpan dalam cookie `HttpOnly` bernama `verifix_session` (`samesite="lax"`, dengan dukungan fallback header `Authorization: Bearer <jwt>` untuk automated testing).
- **`get_current_user(request, db) -> User`:** validasi JWT dan muat `User` dari PostgreSQL (lempar `401 Unauthorized` jika sesi tidak valid atau kedaluwarsa).
- **`get_current_workspace(request, user, db) -> tuple[Workspace, WorkspaceMember]`:**
  - Jika header `X-Workspace-ID` dikirim frontend, verifikasi keanggotaan `user` pada `workspace_members` (lempar `403 Forbidden` jika bukan anggota).
  - Jika header `X-Workspace-ID` tidak disertakan, otomatis pilih workspace default milik `user`.

### 2.2 Endpoint OAuth GitHub Login (`backend/app/api/auth.py`)
- **`GET /api/v1/auth/github/login`:** buat CSRF `state` acak (`secrets.token_urlsafe(32)`), simpan di Redis (`oauth:login:{state}`, TTL 600s), dan redirect ke `https://github.com/login/oauth/authorize?client_id={GITHUB_CLIENT_ID}&state={state}&scope=read:user,user:email`.
- **`GET /api/v1/auth/github/callback`:** validasi `state` di Redis, tukar `code` ke `https://github.com/login/oauth/access_token`, ambil profil dari `GET https://api.github.com/user` (serta `/user/emails` jika email null), upsert `User`, dan jika user baru belum memiliki workspace, otomatis buat Personal Workspace (`"{username}'s Workspace"`, slug unik) dengan `role="owner"`. Set cookie `verifix_session` dan redirect ke `{FRONTEND_URL}/dashboard`.
- **`GET /api/v1/auth/me`:** kembalikan profil `User` aktif beserta daftar `workspaces` dan `role`-nya.
- **`POST /api/v1/auth/logout`:** hapus cookie `verifix_session`.

### 2.3 Penegakan Isolasi Tenant di Seluruh API CRUD
- Terapkan dependency `get_current_workspace` dan filter wajib `Model.workspace_id == workspace.id` pada seluruh endpoint di:
  - `backend/app/api/projects.py`
  - `backend/app/api/incidents.py`
  - `backend/app/api/sandboxes.py` (izinkan membaca profil dengan `workspace_id == workspace.id` atau `workspace_id.is_(None)`, tetapi mutasi `PUT`/`DELETE` hanya untuk milik workspace aktif)
  - Seluruh endpoint CRUD integrasi (`vcs`, `observability`, `llm`, `notifications`).
- Pastikan setiap pembuatan `Incident` (baik lewat webhook maupun pemicu manual) selalu menyalin `incident.workspace_id = project.workspace_id`.

> **Gate Fase 2:** Tulis dan jalankan unit test isolasi tenant untuk memastikan User Workspace A mendapat `403`/`404` saat mencoba mengakses `Project`, `Incident`, atau integrasi milik Workspace B.

---

## FASE 3: Konektor 1-Klik GitHub App & Sentry Public Integration + Webhook Routing

### 3.1 GitHub App 1-Click Connector (`backend/app/integrations/github_app.py` & `api/integrations_github.py`)
- **`GitHubAppService`:**
  - `generate_app_jwt() -> str`: buat JWT `RS256` (`iat = now - 60`, `exp = now + 540`, `iss = settings.GITHUB_APP_ID`) ditandatangani dengan `GITHUB_PRIVATE_KEY` (mendukung `\n` escaped PEM).
  - `get_installation_token(installation_id: int) -> str`: cek cache Redis `gh:inst_token:{installation_id}`; jika miss, panggil `POST https://api.github.com/app/installations/{installation_id}/access_tokens` dengan App JWT, simpan token di Redis dengan TTL `3000` detik (50 menit), dan kembalikan token.
  - `list_installation_repositories(installation_id: int) -> list[dict]`: panggil `GET https://api.github.com/installation/repositories?per_page=100` dengan installation token untuk mengembalikan daftar repo (`id`, `full_name`, `default_branch`, `private`, `html_url`).
- **Endpoints (`backend/app/api/integrations_github.py`):**
  - `GET /api/v1/integrations/github/install-url` (requires `get_current_workspace`): simpan `state` di Redis (`gh:install:{state}` -> `{"user_id", "workspace_id"}`, TTL 600s) dan kembalikan `{"install_url": "https://github.com/apps/{GITHUB_APP_SLUG}/installations/new?state={state}"}`.
  - `GET /api/v1/integrations/github/callback`: validasi `state` di Redis, ambil detail instalasi via `GET https://api.github.com/app/installations/{installation_id}` memakai App JWT (`account.login`, `account.type`), upsert ke `vcs_integrations` (`auth_mode="github_app"`, `workspace_id`, `installation_id`), lalu redirect ke `{FRONTEND_URL}/settings/integrations?github=connected`.
  - `GET /api/v1/integrations/github/{integration_id}/repositories` (requires `get_current_workspace`): verifikasi `integration.workspace_id == workspace.id` dan kembalikan daftar repositori untuk dropdown frontend.

### 3.2 Sentry Public Integration 1-Click Connector (`backend/app/integrations/sentry_app.py` & `api/integrations_sentry.py`)
- **`SentryAppService`:**
  - `exchange_authorization_code(installation_uuid: str, code: str) -> dict`: panggil `POST https://sentry.io/api/0/sentry-app-installations/{installation_uuid}/authorizations/` dengan `grant_type="authorization_code"`, `code`, `client_id`, `client_secret`.
  - `get_valid_sentry_token(db: AsyncSession, integration: ObservabilityIntegration) -> str`:
    - Jika `auth_mode == "manual_token"`, dekripsi `encrypted_token` via Fernet.
    - Jika `auth_mode == "sentry_app"`, cek `token_expires_at` (buffer 5 menit). Jika hampir/sudah kedaluwarsa, kunci dengan `asyncio.Lock` per `integration.id` (mencegah race condition pada single-use `refresh_token`), refresh ulang record dari DB, panggil `POST https://sentry.io/api/0/sentry-app-installations/{installation_uuid}/authorizations/` dengan `grant_type="refresh_token"`, enkripsi `token` & `refreshToken` baru via Fernet, simpan ke DB, dan kembalikan `access_token` baru.
  - `list_organization_projects(db: AsyncSession, integration: ObservabilityIntegration) -> list[dict]`: panggil `GET https://sentry.io/api/0/organizations/{integration.org_slug}/projects/` menggunakan token valid dan kembalikan daftar proyek Sentry (`id`, `slug`, `name`, `platform`).
- **Endpoints (`backend/app/api/integrations_sentry.py`):**
  - `GET /api/v1/integrations/sentry/install-url` (requires `get_current_workspace`): kembalikan `{"install_url": "https://sentry.io/sentry-apps/{SENTRY_APP_SLUG}/external-install/"}`.
  - `GET /api/v1/integrations/sentry/callback` (requires `get_current_workspace` via cookie sesi aktif): terima `code`, `installationId`, `orgSlug`; tukar token via `exchange_authorization_code()`, enkripsi & upsert ke `observability_integrations` (`auth_mode="sentry_app"`, `workspace_id`, `installation_uuid=installationId`, `org_slug`), lalu redirect ke `{FRONTEND_URL}/settings/integrations?sentry=connected`.
  - `GET /api/v1/integrations/sentry/{integration_id}/projects` (requires `get_current_workspace`): kembalikan daftar proyek Sentry untuk dropdown frontend.

### 3.3 Config Resolver & Multi-Tenant Webhook Routing (`config_resolver.py` & `api/webhooks.py`)
- Perbarui `resolve_project_config()` agar otomatis mengambil token aktif melalui `GitHubAppService.get_installation_token(vcs.installation_id)` (jika `auth_mode="github_app"`) dan `SentryAppService.get_valid_sentry_token(db, observability)` (jika `auth_mode="sentry_app"`).
- Perbarui `POST /api/v1/webhooks/ingest` (dan alias `/api/v1/webhooks/sentry`) untuk routing multi-tenant:
  - Ekstrak `installation_uuid = payload.get("installation", {}).get("uuid")` dan `project_slug = payload.get("data", {}).get("issue", {}).get("project", {}).get("slug")`.
  - Jika `installation_uuid` ada: verifikasi signature HMAC-SHA256 raw body menggunakan `settings.SENTRY_CLIENT_SECRET`, cari `ObservabilityIntegration` berdasarkan `installation_uuid` untuk menentukan `workspace_id`, temukan `Project` dengan `(workspace_id, sentry_project_slug=project_slug)`, dan set `incident.workspace_id = project.workspace_id`.
  - Jika `installation_uuid` tidak ada: pertahankan jalur kompatibilitas mode manual lama.

> **Gate Fase 3:** Tulis dan jalankan unit test untuk GitHub App JWT/token cache, Sentry 8-hour token auto-refresh, serta routing webhook global multi-tenant.

---

## FASE 4: Next.js Frontend UI, Dokumentasi & Regression Verification

### 4.1 API Client & Auth Flow (`frontend/lib/api.ts` & `frontend/app/login/page.tsx`)
- Buat wrapper `apiFetch<T>()` yang selalu mengirim `credentials: "include"`, menyisipkan header `X-Workspace-ID` aktif, dan me-redirect ke `/login` jika menerima status `401`.
- Buat halaman `/login` dengan tombol **"Continue with GitHub"** yang mengarah ke `${NEXT_PUBLIC_API_URL}/api/v1/auth/github/login`.

### 4.2 Workspace Switcher, 1-Click Integrations & Project Creation Dropdowns
- Tambahkan pemilih workspace aktif (`X-Workspace-ID`) pada header/sidebar dashboard berdasarkan `GET /api/v1/auth/me`.
- Buat halaman `/settings/integrations` dengan tombol 1-klik **"Connect GitHub"** (`GET /api/v1/integrations/github/install-url`) dan **"Connect Sentry"** (`GET /api/v1/integrations/sentry/install-url`), lengkap dengan daftar akun/organisasi yang terhubung.
- Perbarui form pembuatan Project agar memuat dropdown repositori dari `GET /api/v1/integrations/github/{id}/repositories` dan dropdown proyek Sentry dari `GET /api/v1/integrations/sentry/{id}/projects`.

### 4.3 Update `AGENTS.md` & Full Verification
- Perbarui `AGENTS.md` dengan aturan `TenantScopedMixin`, `get_current_workspace`, GitHub App installation token cache, dan Sentry 8-hour token auto-refresh.
- Jalankan seluruh test suite backend (`pytest`) dan build check frontend (`pnpm build`) hingga 100% lulus.
