/**
 * GitHub OAuth Web Flow, CLI Device Flow, signed stateless HMAC-SHA256 tokens,
 * and AES-256-GCM blind Turing reveal tokens for HomoBench Arena v0.3.
 *
 * Security invariants:
 * - Zero hardcoded secret fallbacks.
 * - Constant-time signature / state comparisons via crypto.subtle.timingSafeEqual.
 * - Domain-separated keys via SHA-256 labels (no cross-purpose token confusion).
 * - No module-level mutable request state.
 */

import type {
  AuthenticatedUser,
  Env,
  SubtleCryptoTimingSafe,
} from "./types.ts";
import { isRecord, readBodyWithLimit } from "./validation.ts";

export const SESSION_COOKIE_NAME = "homobench_session";
export const OAUTH_STATE_COOKIE_NAME = "homobench_oauth_state";
const GITHUB_USER_AGENT = "homobench-arena/0.3";
const WEB_SESSION_TTL_SECONDS = 7 * 24 * 60 * 60; // 7 days
const CLI_TOKEN_TTL_SECONDS = 30 * 24 * 60 * 60; // 30 days
const OAUTH_STATE_TTL_SECONDS = 10 * 60; // 10 minutes
const MAX_AUTH_BODY_BYTES = 16 * 1024; // 16 KiB
const BEARER_HEADER_RE = /^Bearer\s+(\S+)$/i;

export type SessionTokenScope = "web" | "cli";

export interface SessionTokenPayload extends AuthenticatedUser {
  exp: number;
  scope: SessionTokenScope;
}

interface OAuthStatePayload {
  nonce: string;
  exp: number;
  purpose: "oauth_state";
}

export interface TuringRevealPayload {
  matchup_id: string;
  scene_id: string;
  left_entry_id: string;
  right_entry_id: string;
  exp: number;
}

const textEncoder = new TextEncoder();
const textDecoder = new TextDecoder("utf-8", { fatal: true });

function toArrayBuffer(bytes: Uint8Array): ArrayBuffer {
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  return copy.buffer;
}

function base64UrlEncode(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.byteLength; i += 1) {
    binary += String.fromCharCode(bytes[i] ?? 0);
  }
  return btoa(binary).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
}

function base64UrlDecode(input: string): Uint8Array | null {
  if (!/^[A-Za-z0-9_-]+$/.test(input)) {
    return null;
  }
  const padLen = (4 - (input.length % 4)) % 4;
  const normalized = input.replaceAll("-", "+").replaceAll("_", "/") + "=".repeat(padLen);
  let binary: string;
  try {
    binary = atob(normalized);
  } catch {
    return null;
  }
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    out[i] = binary.charCodeAt(i);
  }
  return out;
}

function timingSafeBytesEqual(a: Uint8Array, b: Uint8Array): boolean {
  const subtle = crypto.subtle as SubtleCryptoTimingSafe;
  if (typeof subtle.timingSafeEqual === "function") {
    if (a.byteLength !== b.byteLength) {
      return false;
    }
    return subtle.timingSafeEqual(toArrayBuffer(a), toArrayBuffer(b));
  }
  if (a.byteLength !== b.byteLength) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < a.byteLength; i += 1) {
    diff |= (a[i] ?? 0) ^ (b[i] ?? 0);
  }
  return diff === 0;
}

export async function timingSafeStringEqual(left: string, right: string): Promise<boolean> {
  const [aHash, bHash] = await Promise.all([
    crypto.subtle.digest("SHA-256", textEncoder.encode(left)),
    crypto.subtle.digest("SHA-256", textEncoder.encode(right)),
  ]);
  return timingSafeBytesEqual(new Uint8Array(aHash), new Uint8Array(bHash));
}

async function deriveHmacKey(secret: string, domain: string): Promise<CryptoKey> {
  const keyMaterial = await crypto.subtle.digest(
    "SHA-256",
    textEncoder.encode(`${domain}:${secret}`),
  );
  return crypto.subtle.importKey(
    "raw",
    keyMaterial,
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
}

async function deriveAesKey(secret: string, domain: string): Promise<CryptoKey> {
  const keyMaterial = await crypto.subtle.digest(
    "SHA-256",
    textEncoder.encode(`${domain}:${secret}`),
  );
  return crypto.subtle.importKey(
    "raw",
    keyMaterial,
    { name: "AES-GCM", length: 256 },
    false,
    ["encrypt", "decrypt"],
  );
}

async function signPayload(payload: unknown, secret: string, domain: string): Promise<string> {
  const payloadBytes = textEncoder.encode(JSON.stringify(payload));
  const payloadB64 = base64UrlEncode(payloadBytes);
  const key = await deriveHmacKey(secret, domain);
  const sig = await crypto.subtle.sign("HMAC", key, textEncoder.encode(payloadB64));
  const sigB64 = base64UrlEncode(new Uint8Array(sig));
  return `${payloadB64}.${sigB64}`;
}

async function verifySignedPayload(
  token: string,
  secret: string,
  domain: string,
): Promise<unknown | null> {
  const dotIndex = token.indexOf(".");
  if (dotIndex <= 0 || dotIndex !== token.lastIndexOf(".")) {
    return null;
  }
  const payloadB64 = token.slice(0, dotIndex);
  const sigB64 = token.slice(dotIndex + 1);
  if (!payloadB64 || !sigB64) {
    return null;
  }

  const providedSig = base64UrlDecode(sigB64);
  if (!providedSig) {
    return null;
  }

  const key = await deriveHmacKey(secret, domain);
  const expectedSig = new Uint8Array(
    await crypto.subtle.sign("HMAC", key, textEncoder.encode(payloadB64)),
  );
  if (!timingSafeBytesEqual(providedSig, expectedSig)) {
    return null;
  }

  const payloadBytes = base64UrlDecode(payloadB64);
  if (!payloadBytes) {
    return null;
  }

  try {
    return JSON.parse(textDecoder.decode(payloadBytes));
  } catch {
    return null;
  }
}

export function isOAuthConfigured(env: Env): boolean {
  return Boolean(env.GITHUB_CLIENT_ID && env.GITHUB_CLIENT_SECRET && env.SESSION_SECRET);
}

export function isSubmissionAuthRequired(env: Env): boolean {
  if (env.ALLOW_UNAUTHENTICATED_DEV === "true") {
    return false;
  }
  return true;
}

export async function signSessionToken(
  user: AuthenticatedUser,
  scope: SessionTokenScope,
  secret: string,
  ttlSeconds: number = scope === "cli" ? CLI_TOKEN_TTL_SECONDS : WEB_SESSION_TTL_SECONDS,
): Promise<string> {
  const exp = Math.floor(Date.now() / 1000) + ttlSeconds;
  const payload: SessionTokenPayload = {
    github_id: user.github_id,
    github_login: user.github_login,
    avatar_url: user.avatar_url,
    profile_url: user.profile_url,
    exp,
    scope,
  };
  return signPayload(payload, secret, "homobench:session:v1");
}

export async function verifySessionToken(
  token: string,
  secret: string,
  allowedScopes: readonly SessionTokenScope[] = ["web", "cli"],
): Promise<SessionTokenPayload | null> {
  const parsed = await verifySignedPayload(token, secret, "homobench:session:v1");
  if (!isRecord(parsed)) {
    return null;
  }
  if (
    typeof parsed.github_id !== "string" ||
    parsed.github_id.length === 0 ||
    typeof parsed.github_login !== "string" ||
    parsed.github_login.length === 0 ||
    typeof parsed.avatar_url !== "string" ||
    typeof parsed.profile_url !== "string" ||
    typeof parsed.exp !== "number" ||
    !Number.isFinite(parsed.exp) ||
    (parsed.scope !== "web" && parsed.scope !== "cli")
  ) {
    return null;
  }
  if (!allowedScopes.includes(parsed.scope)) {
    return null;
  }
  if (parsed.exp <= Math.floor(Date.now() / 1000)) {
    return null;
  }
  return {
    github_id: parsed.github_id,
    github_login: parsed.github_login,
    avatar_url: parsed.avatar_url,
    profile_url: parsed.profile_url,
    exp: parsed.exp,
    scope: parsed.scope,
  };
}

/**
 * Encrypts + authenticates a Turing reveal token using AES-256-GCM so clients
 * cannot decode or tamper with entry IDs before submitting a blind vote.
 */
export async function encryptRevealToken(
  payload: TuringRevealPayload,
  secret: string,
): Promise<string> {
  const key = await deriveAesKey(secret, "homobench:turing_reveal:v1");
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const plaintext = textEncoder.encode(JSON.stringify(payload));
  const ciphertext = new Uint8Array(
    await crypto.subtle.encrypt({ name: "AES-GCM", iv }, key, plaintext),
  );
  return `${base64UrlEncode(iv)}.${base64UrlEncode(ciphertext)}`;
}

export async function decryptRevealToken(
  token: string,
  secret: string,
): Promise<TuringRevealPayload | null> {
  const dotIndex = token.indexOf(".");
  if (dotIndex <= 0 || dotIndex !== token.lastIndexOf(".")) {
    return null;
  }
  const iv = base64UrlDecode(token.slice(0, dotIndex));
  const ciphertext = base64UrlDecode(token.slice(dotIndex + 1));
  if (!iv || iv.byteLength !== 12 || !ciphertext || ciphertext.byteLength < 16) {
    return null;
  }
  const key = await deriveAesKey(secret, "homobench:turing_reveal:v1");
  let plaintext: ArrayBuffer;
  try {
    plaintext = await crypto.subtle.decrypt(
      { name: "AES-GCM", iv: toArrayBuffer(iv) },
      key,
      toArrayBuffer(ciphertext),
    );
  } catch {
    return null;
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(textDecoder.decode(new Uint8Array(plaintext)));
  } catch {
    return null;
  }
  if (!isRecord(parsed)) {
    return null;
  }
  if (
    typeof parsed.matchup_id !== "string" ||
    parsed.matchup_id.length === 0 ||
    typeof parsed.scene_id !== "string" ||
    parsed.scene_id.length === 0 ||
    typeof parsed.left_entry_id !== "string" ||
    parsed.left_entry_id.length === 0 ||
    typeof parsed.right_entry_id !== "string" ||
    parsed.right_entry_id.length === 0 ||
    typeof parsed.exp !== "number" ||
    !Number.isFinite(parsed.exp)
  ) {
    return null;
  }
  if (parsed.exp <= Math.floor(Date.now() / 1000)) {
    return null;
  }
  return {
    matchup_id: parsed.matchup_id,
    scene_id: parsed.scene_id,
    left_entry_id: parsed.left_entry_id,
    right_entry_id: parsed.right_entry_id,
    exp: parsed.exp,
  };
}

function getCookieValue(cookieHeader: string | null, name: string): string | null {
  if (!cookieHeader) {
    return null;
  }
  const parts = cookieHeader.split(";");
  for (const part of parts) {
    const eqIndex = part.indexOf("=");
    if (eqIndex <= 0) {
      continue;
    }
    const key = part.slice(0, eqIndex).trim();
    if (key === name) {
      return part.slice(eqIndex + 1).trim();
    }
  }
  return null;
}

function buildCookieHeader(
  request: Request,
  name: string,
  value: string,
  maxAgeSeconds: number,
): string {
  const isHttps = new URL(request.url).protocol === "https:";
  const attrs = [
    `${name}=${value}`,
    "HttpOnly",
    "SameSite=Lax",
    "Path=/",
    `Max-Age=${maxAgeSeconds}`,
  ];
  if (isHttps) {
    attrs.push("Secure");
  }
  return attrs.join("; ");
}

/**
 * Resolves the authenticated GitHub user from either:
 * 1. `Authorization: Bearer <cli_token>` (takes precedence if present; invalid Bearer returns null)
 * 2. `homobench_session` HttpOnly signed cookie
 */
export async function resolveAuthenticatedUser(
  request: Request,
  env: Env,
): Promise<AuthenticatedUser | null> {
  const secret = env.SESSION_SECRET;
  if (!secret || secret.length === 0) {
    return null;
  }

  const authHeader = request.headers.get("Authorization");
  if (authHeader && authHeader.trim().length > 0) {
    const match = BEARER_HEADER_RE.exec(authHeader.trim());
    if (!match || !match[1]) {
      return null;
    }
    const session = await verifySessionToken(match[1], secret, ["cli", "web"]);
    if (!session) {
      return null;
    }
    return {
      github_id: session.github_id,
      github_login: session.github_login,
      avatar_url: session.avatar_url,
      profile_url: session.profile_url,
    };
  }

  const cookieToken = getCookieValue(request.headers.get("Cookie"), SESSION_COOKIE_NAME);
  if (!cookieToken) {
    return null;
  }
  const session = await verifySessionToken(cookieToken, secret, ["web"]);
  if (!session) {
    return null;
  }
  return {
    github_id: session.github_id,
    github_login: session.github_login,
    avatar_url: session.avatar_url,
    profile_url: session.profile_url,
  };
}

function sanitizeHttpsUrl(raw: unknown, fallback: string): string {
  if (typeof raw !== "string") {
    return fallback;
  }
  try {
    const parsed = new URL(raw);
    if (parsed.protocol === "https:") {
      return parsed.toString();
    }
  } catch {
    // ignore invalid URL
  }
  return fallback;
}

async function fetchGitHubUser(accessToken: string): Promise<AuthenticatedUser | null> {
  const res = await fetch("https://api.github.com/user", {
    method: "GET",
    headers: {
      Authorization: `Bearer ${accessToken}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": GITHUB_USER_AGENT,
    },
  });
  if (!res.ok) {
    return null;
  }
  const raw: unknown = await res.json();
  if (!isRecord(raw)) {
    return null;
  }
  const id = raw.id;
  const login = raw.login;
  if ((typeof id !== "number" && typeof id !== "string") || typeof login !== "string" || login.trim().length === 0) {
    return null;
  }
  const normalizedLogin = login.trim();
  const profileFallback = `https://github.com/${encodeURIComponent(normalizedLogin)}`;
  return {
    github_id: String(id),
    github_login: normalizedLogin,
    avatar_url: sanitizeHttpsUrl(raw.avatar_url, ""),
    profile_url: sanitizeHttpsUrl(raw.html_url, profileFallback),
  };
}

async function upsertGitHubUser(env: Env, user: AuthenticatedUser): Promise<void> {
  const now = new Date().toISOString();
  await env.DB.prepare(
    `INSERT INTO users (github_id, github_login, avatar_url, profile_url, created_at, updated_at)
     VALUES (?, ?, ?, ?, ?, ?)
     ON CONFLICT(github_id) DO UPDATE SET
       github_login = excluded.github_login,
       avatar_url = excluded.avatar_url,
       profile_url = excluded.profile_url,
       updated_at = excluded.updated_at`,
  )
    .bind(
      user.github_id,
      user.github_login,
      user.avatar_url,
      user.profile_url,
      now,
      now,
    )
    .run();
}

function authJsonResponse(
  body: unknown,
  status = 200,
  extraHeaders?: HeadersInit,
): Response {
  const headers = new Headers({
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization",
    "Access-Control-Max-Age": "86400",
  });
  if (extraHeaders) {
    const extra = new Headers(extraHeaders);
    extra.forEach((value, key) => {
      headers.append(key, value);
    });
  }
  return new Response(JSON.stringify(body), { status, headers });
}

export async function handleGitHubLogin(request: Request, env: Env): Promise<Response> {
  if (!isOAuthConfigured(env)) {
    return authJsonResponse(
      {
        error: "GitHub OAuth is not configured.",
        oauth_configured: false,
      },
      503,
    );
  }

  const url = new URL(request.url);
  const nonce = crypto.randomUUID().replaceAll("-", "");
  const statePayload: OAuthStatePayload = {
    nonce,
    exp: Math.floor(Date.now() / 1000) + OAUTH_STATE_TTL_SECONDS,
    purpose: "oauth_state",
  };
  const signedState = await signPayload(statePayload, env.SESSION_SECRET!, "homobench:oauth_state:v1");
  const redirectUri = `${url.origin}/api/auth/github/callback`;

  const authorizeUrl = new URL("https://github.com/login/oauth/authorize");
  authorizeUrl.searchParams.set("client_id", env.GITHUB_CLIENT_ID!);
  authorizeUrl.searchParams.set("redirect_uri", redirectUri);
  authorizeUrl.searchParams.set("scope", "read:user");
  authorizeUrl.searchParams.set("state", nonce);

  const headers = new Headers({
    Location: authorizeUrl.toString(),
    "Cache-Control": "no-store",
  });
  headers.append(
    "Set-Cookie",
    buildCookieHeader(request, OAUTH_STATE_COOKIE_NAME, signedState, OAUTH_STATE_TTL_SECONDS),
  );
  return new Response(null, { status: 302, headers });
}

export async function handleGitHubCallback(request: Request, env: Env): Promise<Response> {
  if (!isOAuthConfigured(env)) {
    return authJsonResponse(
      {
        error: "GitHub OAuth is not configured.",
        oauth_configured: false,
      },
      503,
    );
  }

  const url = new URL(request.url);
  const code = url.searchParams.get("code")?.trim() ?? "";
  const stateParam = url.searchParams.get("state")?.trim() ?? "";
  const stateCookie = getCookieValue(request.headers.get("Cookie"), OAUTH_STATE_COOKIE_NAME);
  const clearStateCookie = buildCookieHeader(request, OAUTH_STATE_COOKIE_NAME, "", 0);

  if (!code || !stateParam || !stateCookie) {
    return authJsonResponse(
      { error: "Missing OAuth code or state cookie." },
      400,
      { "Set-Cookie": clearStateCookie },
    );
  }

  const parsedState = await verifySignedPayload(
    stateCookie,
    env.SESSION_SECRET!,
    "homobench:oauth_state:v1",
  );
  if (
    !isRecord(parsedState) ||
    parsedState.purpose !== "oauth_state" ||
    typeof parsedState.nonce !== "string" ||
    typeof parsedState.exp !== "number" ||
    parsedState.exp <= Math.floor(Date.now() / 1000)
  ) {
    return authJsonResponse(
      { error: "Invalid or expired OAuth state." },
      400,
      { "Set-Cookie": clearStateCookie },
    );
  }

  const stateMatches = await timingSafeStringEqual(stateParam, parsedState.nonce);
  if (!stateMatches) {
    return authJsonResponse(
      { error: "OAuth CSRF state mismatch." },
      400,
      { "Set-Cookie": clearStateCookie },
    );
  }

  const redirectUri = `${url.origin}/api/auth/github/callback`;
  const tokenRes = await fetch("https://github.com/login/oauth/access_token", {
    method: "POST",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
      "User-Agent": GITHUB_USER_AGENT,
    },
    body: JSON.stringify({
      client_id: env.GITHUB_CLIENT_ID!,
      client_secret: env.GITHUB_CLIENT_SECRET!,
      code,
      redirect_uri: redirectUri,
    }),
  });

  if (!tokenRes.ok) {
    return authJsonResponse(
      { error: "Failed to exchange OAuth code with GitHub." },
      502,
      { "Set-Cookie": clearStateCookie },
    );
  }

  const tokenData: unknown = await tokenRes.json();
  if (!isRecord(tokenData) || typeof tokenData.access_token !== "string" || tokenData.access_token.length === 0) {
    return authJsonResponse(
      { error: "GitHub OAuth token exchange failed." },
      400,
      { "Set-Cookie": clearStateCookie },
    );
  }

  const user = await fetchGitHubUser(tokenData.access_token);
  if (!user) {
    return authJsonResponse(
      { error: "Failed to fetch GitHub user profile." },
      502,
      { "Set-Cookie": clearStateCookie },
    );
  }

  await upsertGitHubUser(env, user);

  const sessionToken = await signSessionToken(user, "web", env.SESSION_SECRET!);
  const headers = new Headers({
    Location: "/",
    "Cache-Control": "no-store",
  });
  headers.append("Set-Cookie", clearStateCookie);
  headers.append(
    "Set-Cookie",
    buildCookieHeader(request, SESSION_COOKIE_NAME, sessionToken, WEB_SESSION_TTL_SECONDS),
  );
  return new Response(null, { status: 302, headers });
}

export async function handleAuthMe(request: Request, env: Env): Promise<Response> {
  const oauthConfigured = isOAuthConfigured(env);
  const user = await resolveAuthenticatedUser(request, env);
  if (!user) {
    return authJsonResponse({
      authenticated: false,
      user: null,
      oauth_configured: oauthConfigured,
    });
  }
  return authJsonResponse({
    authenticated: true,
    user,
    oauth_configured: oauthConfigured,
  });
}

export function handleAuthLogout(request: Request): Response {
  return authJsonResponse(
    { ok: true, authenticated: false },
    200,
    {
      "Set-Cookie": buildCookieHeader(request, SESSION_COOKIE_NAME, "", 0),
    },
  );
}

export async function handleDeviceStart(env: Env): Promise<Response> {
  if (!env.GITHUB_CLIENT_ID || !env.SESSION_SECRET) {
    return authJsonResponse(
      {
        error: "GitHub Device Flow is not configured.",
        oauth_configured: false,
      },
      503,
    );
  }

  const res = await fetch("https://github.com/login/device/code", {
    method: "POST",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
      "User-Agent": GITHUB_USER_AGENT,
    },
    body: JSON.stringify({
      client_id: env.GITHUB_CLIENT_ID,
      scope: "read:user",
    }),
  });

  if (!res.ok) {
    return authJsonResponse(
      { error: "Failed to initiate GitHub Device Flow." },
      502,
    );
  }

  const data: unknown = await res.json();
  if (
    !isRecord(data) ||
    typeof data.device_code !== "string" ||
    typeof data.user_code !== "string" ||
    typeof data.verification_uri !== "string"
  ) {
    return authJsonResponse(
      { error: "Unexpected response from GitHub Device Flow." },
      502,
    );
  }

  return authJsonResponse({
    device_code: data.device_code,
    user_code: data.user_code,
    verification_uri: data.verification_uri,
    expires_in: typeof data.expires_in === "number" ? data.expires_in : 900,
    interval: typeof data.interval === "number" ? data.interval : 5,
  });
}

export async function handleDevicePoll(request: Request, env: Env): Promise<Response> {
  if (!env.GITHUB_CLIENT_ID || !env.SESSION_SECRET) {
    return authJsonResponse(
      {
        error: "GitHub Device Flow is not configured.",
        oauth_configured: false,
      },
      503,
    );
  }

  const bodyResult = await readBodyWithLimit(request, MAX_AUTH_BODY_BYTES);
  if (!bodyResult.ok) {
    return authJsonResponse({ error: bodyResult.error }, bodyResult.status);
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(textDecoder.decode(bodyResult.bytes));
  } catch {
    return authJsonResponse({ error: "Request body must be valid JSON." }, 400);
  }

  if (!isRecord(parsed) || typeof parsed.device_code !== "string" || parsed.device_code.trim().length === 0) {
    return authJsonResponse({ error: "device_code is required." }, 400);
  }

  const tokenRes = await fetch("https://github.com/login/oauth/access_token", {
    method: "POST",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
      "User-Agent": GITHUB_USER_AGENT,
    },
    body: JSON.stringify({
      client_id: env.GITHUB_CLIENT_ID,
      device_code: parsed.device_code.trim(),
      grant_type: "urn:ietf:params:oauth:grant-type:device_code",
    }),
  });

  if (!tokenRes.ok) {
    return authJsonResponse(
      { error: "Failed to poll GitHub Device Flow." },
      502,
    );
  }

  const data: unknown = await tokenRes.json();
  if (!isRecord(data)) {
    return authJsonResponse({ error: "Unexpected response from GitHub." }, 502);
  }

  if (typeof data.error === "string") {
    if (data.error === "authorization_pending") {
      return authJsonResponse({ status: "pending" });
    }
    if (data.error === "slow_down") {
      return authJsonResponse({
        status: "slow_down",
        interval: typeof data.interval === "number" ? data.interval : 10,
      });
    }
    return authJsonResponse(
      {
        status: "error",
        error: data.error,
        error_description:
          typeof data.error_description === "string" ? data.error_description : undefined,
      },
      400,
    );
  }

  if (typeof data.access_token !== "string" || data.access_token.length === 0) {
    return authJsonResponse({ error: "Missing access_token in GitHub response." }, 400);
  }

  const user = await fetchGitHubUser(data.access_token);
  if (!user) {
    return authJsonResponse({ error: "Failed to fetch GitHub user profile." }, 502);
  }

  await upsertGitHubUser(env, user);

  const token = await signSessionToken(user, "cli", env.SESSION_SECRET);
  return authJsonResponse({
    status: "authorized",
    token,
    user,
  });
}
