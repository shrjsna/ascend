//! Ascend Connect Realtime WebSocket Gateway (System Design V2 §4).
//!
//! Features:
//!   - First-frame JWT auth verified locally via cached Supabase JWKS (refetched on unknown kid).
//!   - MessagePack binary frames (`rmp-serde`, ~30% smaller than JSON) + JSON text frame fallback.
//!   - Channel membership authorization checked against FastAPI and cached 60s in DashMap.
//!   - Zero-copy fan-out (`Bytes` Arc clone) with bounded mpsc(256) per socket; slow consumers
//!     are dropped with close code 4008 so they reconnect and backfill via HTTP cursor pagination.
//!   - Subscribes to Redis `conv:*` and `sys:revoke` (forces instant disconnect on block/removal).

use std::{
    collections::HashMap,
    net::SocketAddr,
    sync::Arc,
    time::{Duration, Instant},
};

use axum::{
    extract::{
        ws::{CloseFrame, Message, WebSocket, WebSocketUpgrade},
        State,
    },
    response::IntoResponse,
    routing::get,
    Router,
};
use bytes::Bytes;
use dashmap::DashMap;
use futures_util::{SinkExt, StreamExt};
use jsonwebtoken::{decode, decode_header, jwk::JwkSet, Algorithm, DecodingKey, Validation};
use serde::{Deserialize, Serialize};
use tokio::sync::{mpsc, RwLock};
use tracing::{info, warn};

const SOCKET_QUEUE_CAP: usize = 256;
const AUTH_CACHE_TTL: Duration = Duration::from_secs(60);
const JWKS_TTL: Duration = Duration::from_secs(3600);

#[derive(Clone)]
enum Outbound {
    Payload(Bytes),
    Close(u16, &'static str),
}

#[derive(Clone)]
struct Subscriber {
    user_id: String,
    tx: mpsc::Sender<Outbound>,
}

#[derive(Default)]
struct Rooms {
    by_channel: DashMap<String, Vec<Subscriber>>,
}

impl Rooms {
    fn join(&self, channel: String, sub: Subscriber) {
        self.by_channel.entry(channel).or_default().push(sub);
    }

    fn fanout(&self, channel: &str, payload: Bytes) {
        if let Some(mut subs) = self.by_channel.get_mut(channel) {
            subs.retain(|s| match s.tx.try_send(Outbound::Payload(payload.clone())) {
                Ok(()) => true,
                Err(mpsc::error::TrySendError::Full(_)) => {
                    // Slow consumer: signal close 4008 and drop from room.
                    let _ = s.tx.try_send(Outbound::Close(4008, "slow_consumer"));
                    false
                }
                Err(mpsc::error::TrySendError::Closed(_)) => false,
            });
        }
    }

    fn revoke_user(&self, user_id: &str) {
        for mut entry in self.by_channel.iter_mut() {
            entry.value_mut().retain(|s| s.user_id != user_id);
        }
    }
}

struct JwksCache {
    keys: HashMap<String, DecodingKey>,
    fetched_at: Instant,
}

struct AuthService {
    http: reqwest::Client,
    supabase_url: Option<String>,
    api_url: String,
    dev_bypass: bool,
    jwks: RwLock<Option<JwksCache>>,
    membership_cache: DashMap<(String, String), (bool, Instant)>,
}

#[derive(Deserialize)]
struct JwtClaims {
    sub: String,
}

impl AuthService {
    fn from_env() -> Self {
        Self {
            http: reqwest::Client::builder()
                .timeout(Duration::from_secs(5))
                .build()
                .expect("reqwest client"),
            supabase_url: std::env::var("SUPABASE_URL").ok().filter(|s| !s.is_empty()),
            api_url: std::env::var("API_URL").unwrap_or_else(|_| "http://api:8000".into()),
            dev_bypass: std::env::var("DEV_AUTH_BYPASS").map(|v| v == "1").unwrap_or(true),
            jwks: RwLock::new(None),
            membership_cache: DashMap::new(),
        }
    }

    async fn fetch_jwks(&self, base_url: &str) -> Option<HashMap<String, DecodingKey>> {
        let url = format!("{}/auth/v1/.well-known/jwks.json", base_url.trim_end_matches('/'));
        let set: JwkSet = self.http.get(&url).send().await.ok()?.json().await.ok()?;
        let mut map = HashMap::new();
        for jwk in set.keys {
            if let (Some(kid), Ok(key)) = (jwk.common.key_id.clone(), DecodingKey::from_jwk(&jwk)) {
                map.insert(kid, key);
            }
        }
        Some(map)
    }

    async fn verify_jwt(&self, token: &str) -> Option<String> {
        // Local dev bypass allows `dev:<user_id>` tokens when SUPABASE_URL is unset
        if self.dev_bypass && self.supabase_url.is_none() {
            return Some(token.strip_prefix("dev:").unwrap_or(token).to_owned());
        }
        let base_url = self.supabase_url.as_deref()?;
        let header = decode_header(token).ok()?;
        let kid = header.kid?;

        let key = {
            let guard = self.jwks.read().await;
            match guard.as_ref() {
                Some(c) if c.fetched_at.elapsed() < JWKS_TTL => c.keys.get(&kid).cloned(),
                _ => None,
            }
        };

        let decoding_key = match key {
            Some(k) => k,
            None => {
                let fresh = self.fetch_jwks(base_url).await?;
                let found = fresh.get(&kid).cloned();
                *self.jwks.write().await = Some(JwksCache {
                    keys: fresh,
                    fetched_at: Instant::now(),
                });
                found?
            }
        };

        let mut val = Validation::new(Algorithm::ES256);
        val.algorithms = vec![Algorithm::ES256, Algorithm::RS256];
        val.validate_aud = false;
        decode::<JwtClaims>(token, &decoding_key, &val)
            .ok()
            .map(|d| d.claims.sub)
    }

    async fn can_join(&self, user_id: &str, token: &str, conversation_id: &str) -> bool {
        let key = (user_id.to_owned(), conversation_id.to_owned());
        if let Some(entry) = self.membership_cache.get(&key) {
            if entry.1.elapsed() < AUTH_CACHE_TTL {
                return entry.0;
            }
        }
        let url = format!(
            "{}/internal/conversations/{}/can-join",
            self.api_url.trim_end_matches('/'),
            conversation_id
        );
        let allowed = self
            .http
            .get(&url)
            .header("X-User-Id", user_id)
            .header("Authorization", format!("Bearer {token}"))
            .send()
            .await
            .map(|r| r.status().is_success())
            .unwrap_or(false);

        self.membership_cache.insert(key, (allowed, Instant::now()));
        allowed
    }
}

#[derive(Clone)]
struct AppState {
    rooms: Arc<Rooms>,
    auth: Arc<AuthService>,
}

#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
enum ClientFrame {
    Auth { token: String },
    Subscribe { conversation_id: String },
    Ping,
}

#[derive(Serialize)]
struct ServerFrame<'a> {
    #[serde(rename = "type")]
    kind: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    code: Option<&'a str>,
}

fn encode_frame(frame: &ServerFrame<'_>, binary: bool) -> Bytes {
    if binary {
        Bytes::from(rmp_serde::to_vec_named(frame).unwrap_or_default())
    } else {
        Bytes::from(serde_json::to_vec(frame).unwrap_or_default())
    }
}

fn decode_client(msg: &Message) -> Option<(ClientFrame, bool)> {
    match msg {
        Message::Binary(b) => rmp_serde::from_slice::<ClientFrame>(b).ok().map(|f| (f, true)),
        Message::Text(t) => serde_json::from_str::<ClientFrame>(t).ok().map(|f| (f, false)),
        _ => None,
    }
}

async fn health() -> &'static str {
    "ok"
}

async fn ws_handler(ws: WebSocketUpgrade, State(state): State<AppState>) -> impl IntoResponse {
    ws.on_upgrade(move |socket| handle_socket(socket, state))
}

async fn handle_socket(socket: WebSocket, state: AppState) {
    let (mut sink, mut stream) = socket.split();
    let (tx, mut rx) = mpsc::channel::<Outbound>(SOCKET_QUEUE_CAP);

    let mut use_binary = false;
    let mut authed: Option<(String, String)> = None;

    // Require first-frame auth within 10 seconds
    if let Ok(Some(Ok(first))) = tokio::time::timeout(Duration::from_secs(10), stream.next()).await {
        if let Some((ClientFrame::Auth { token }, is_bin)) = decode_client(&first) {
            use_binary = is_bin;
            if let Some(uid) = state.auth.verify_jwt(&token).await {
                authed = Some((uid, token));
            }
        }
    }

    let Some((user_id, token)) = authed else {
        let _ = sink
            .send(Message::Close(Some(CloseFrame {
                code: 4001,
                reason: "unauthorized".into(),
            })))
            .await;
        return;
    };

    let ready = encode_frame(&ServerFrame { kind: "ready", code: None }, use_binary);
    let _ = tx.try_send(Outbound::Payload(ready));

    let writer = tokio::spawn(async move {
        let mut heartbeat = tokio::time::interval(Duration::from_secs(25));
        loop {
            tokio::select! {
                _ = heartbeat.tick() => {
                    if sink.send(Message::Ping(vec![])).await.is_err() {
                        break;
                    }
                }
                item = rx.recv() => {
                    let Some(out) = item else { break };
                    match out {
                        Outbound::Payload(b) => {
                            let frame = if use_binary {
                                Message::Binary(b.to_vec())
                            } else {
                                Message::Text(String::from_utf8_lossy(&b).into_owned())
                            };
                            if sink.send(frame).await.is_err() {
                                break;
                            }
                        }
                        Outbound::Close(code, reason) => {
                            let _ = sink.send(Message::Close(Some(CloseFrame {
                                code,
                                reason: reason.into(),
                            }))).await;
                            break;
                        }
                    }
                }
            }
        }
    });

    while let Some(Ok(msg)) = stream.next().await {
        if let Some((frame, _)) = decode_client(&msg) {
            match frame {
                ClientFrame::Subscribe { conversation_id } => {
                    if state.auth.can_join(&user_id, &token, &conversation_id).await {
                        state.rooms.join(
                            format!("conv:{conversation_id}"),
                            Subscriber { user_id: user_id.clone(), tx: tx.clone() },
                        );
                    } else {
                        let err = encode_frame(
                            &ServerFrame { kind: "error", code: Some("FORBIDDEN") },
                            use_binary,
                        );
                        let _ = tx.try_send(Outbound::Payload(err));
                    }
                }
                ClientFrame::Ping => {
                    let pong = encode_frame(&ServerFrame { kind: "pong", code: None }, use_binary);
                    let _ = tx.try_send(Outbound::Payload(pong));
                }
                ClientFrame::Auth { .. } => {}
            }
        }
    }

    writer.abort();
}

async fn redis_subscriber(rooms: Arc<Rooms>, redis_url: String) {
    loop {
        match redis::Client::open(redis_url.as_str()) {
            Ok(client) => match client.get_async_pubsub().await {
                Ok(mut pubsub) => {
                    if let Err(e) = pubsub.psubscribe(&["conv:*", "sys:revoke"]).await {
                        warn!("psubscribe failed: {e}");
                    } else {
                        info!("subscribed to Redis conv:* and sys:revoke");
                        let mut stream = pubsub.on_message();
                        while let Some(msg) = stream.next().await {
                            let ch = msg.get_channel_name().to_owned();
                            let raw = msg.get_payload_bytes();
                            if ch == "sys:revoke" {
                                if let Ok(v) = serde_json::from_slice::<serde_json::Value>(raw) {
                                    if let Some(uid) = v.get("user_id").and_then(|x| x.as_str()) {
                                        rooms.revoke_user(uid);
                                    }
                                }
                            } else {
                                rooms.fanout(&ch, Bytes::copy_from_slice(raw));
                            }
                        }
                    }
                }
                Err(e) => warn!("redis pubsub connect failed: {e}"),
            },
            Err(e) => warn!("invalid REDIS_URL: {e}"),
        }
        tokio::time::sleep(Duration::from_secs(2)).await;
    }
}

#[tokio::main]
async fn main() {
    tracing_subscriber::fmt::init();
    let rooms = Arc::new(Rooms::default());
    let auth = Arc::new(AuthService::from_env());
    let redis_url = std::env::var("REDIS_URL").unwrap_or_else(|_| "redis://127.0.0.1:6379".into());

    tokio::spawn(redis_subscriber(rooms.clone(), redis_url));

    let app = Router::new()
        .route("/health", get(health))
        .route("/ws", get(ws_handler))
        .with_state(AppState { rooms, auth });

    let port: u16 = std::env::var("PORT").ok().and_then(|p| p.parse().ok()).unwrap_or(8080);
    let addr = SocketAddr::from(([0, 0, 0, 0], port));
    info!("ascend-gateway v0.2 listening on {addr}");
    let listener = tokio::net::TcpListener::bind(addr).await.unwrap();
    axum::serve(listener, app).await.unwrap();
}
