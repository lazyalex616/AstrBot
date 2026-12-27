//! Account-local message index. A transaction updates the timeline, deduplication key,
//! original protobuf for quotes/downloads, and chat preview together.
use std::path::Path;

use anyhow::{Context, Result, ensure};
use redb::{Database, ReadableDatabase, ReadableTable, TableDefinition};
use serde::{Deserialize, Serialize};
use whatsapp_rust::prelude::*;

const CHATS: TableDefinition<&str, &[u8]> = TableDefinition::new("chats");
const MESSAGES: TableDefinition<(&str, i64, &str), &[u8]> = TableDefinition::new("messages");
const TIMES: TableDefinition<(&str, &str), i64> = TableDefinition::new("times");
const WIRE: TableDefinition<(&str, &str), &[u8]> = TableDefinition::new("wire");
const ACCOUNT: TableDefinition<&str, &str> = TableDefinition::new("owner");

#[derive(Default, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct Chat {
    pub chat: String,
    pub name: String,
    pub preview: String,
    pub timestamp: i64,
    pub unread: usize,
    pub pinned: bool,
    pub archived: bool,
}

#[derive(Default, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct Message {
    pub chat: String,
    pub message_id: String,
    pub sender: String,
    pub name: String,
    pub text: String,
    pub kind: String,
    pub mime: String,
    pub filename: String,
    pub timestamp: i64,
    pub from_me: bool,
    pub is_group: bool,
    pub mentions: Vec<String>,
    pub mentioned_me: bool,
    pub reply_to: String,
    pub reply_sender: String,
    pub reply_to_me: bool,
    pub quote: String,
    pub receipt: String,
    pub starred: bool,
    pub reaction: String,
    pub path: String,
}

impl Message {
    pub fn summary(&self) -> String {
        let body = if self.text.is_empty() {
            &self.filename
        } else {
            &self.text
        };
        let label: String = body
            .lines()
            .next()
            .unwrap_or("")
            .chars()
            .take(110)
            .collect();
        if self.kind == "revoke" {
            return "消息已撤回".to_owned();
        }
        if self.kind == "text" {
            label
        } else {
            format!("[{}] {label}", self.kind)
        }
    }
}

pub struct Store(Database);

impl Store {
    pub fn open(dir: &Path) -> Result<Self> {
        let db = Database::create(dir.join("messages.redb"))
            .context("Cannot open message store. Use a separate directory per running profile")?;
        Self::init(db)
    }

    #[cfg(test)]
    pub fn memory() -> Result<Self> {
        Self::init(Database::builder().create_with_backend(redb::backends::InMemoryBackend::new())?)
    }

    fn init(db: Database) -> Result<Self> {
        let tx = db.begin_write()?;
        tx.open_table(CHATS)?;
        tx.open_table(MESSAGES)?;
        tx.open_table(TIMES)?;
        tx.open_table(WIRE)?;
        tx.open_table(ACCOUNT)?;
        tx.commit()?;
        Ok(Self(db))
    }

    /// Remember a confirmed unlink across restarts. A network interruption or
    /// exhausted QR timer must never select a different device database.
    pub fn unlinked(&self) -> Result<()> {
        let tx = self.0.begin_write()?;
        tx.open_table(ACCOUNT)?.insert("unlinked", "yes")?;
        tx.commit()?;
        Ok(())
    }

    /// Generation zero is the original installation. Reserve a fresh device
    /// filename only after explicit re-pairing and keep all prior databases.
    pub fn device_file(&self, reconnect: bool) -> Result<Option<String>> {
        let tx = self.0.begin_write()?;
        let mut n;
        {
            let mut table = tx.open_table(ACCOUNT)?;
            n = table
                .get("device")?
                .map(|v| v.value().parse::<u64>())
                .transpose()?
                .unwrap_or_default();
            if table.get("unlinked")?.is_some() {
                if !reconnect {
                    return Ok(None);
                }
                n = n.checked_add(1).context("Device generation exhausted")?;
                table.insert("device", n.to_string().as_str())?;
                table.remove("unlinked")?;
            }
        }
        tx.commit()?;
        Ok(Some(if n == 0 {
            "device.sqlite3".into()
        } else {
            format!("device-{n}.sqlite3")
        }))
    }

    pub fn bind(&self, me: &str) -> Result<()> {
        ensure!(!me.is_empty(), "Account identity unavailable");
        let tx = self.0.begin_write()?;
        {
            let mut table = tx.open_table(ACCOUNT)?;
            if let Some(owner) = table.get("pn")? {
                ensure!(
                    owner.value() == me,
                    "Account changed. Choose a new profile directory"
                );
                return Ok(());
            }
            table.insert("pn", me)?;
        }
        tx.commit()?;
        Ok(())
    }

    pub fn insert(&self, rows: &[(Message, Vec<u8>)], title: &str, unread: bool) -> Result<usize> {
        let tx = self.0.begin_write()?;
        let mut count = 0;
        {
            let mut chats = tx.open_table(CHATS)?;
            let mut messages = tx.open_table(MESSAGES)?;
            let mut times = tx.open_table(TIMES)?;
            let mut wire = tx.open_table(WIRE)?;
            for (m, raw) in rows {
                let addr = m.chat.as_str();
                let id = m.message_id.as_str();
                if id.is_empty() || times.get((addr, id))?.is_some() {
                    continue;
                }
                let mut chat: Chat = chats
                    .get(addr)?
                    .map(|v| serde_json::from_slice(v.value()))
                    .transpose()?
                    .unwrap_or_default();
                chat.chat = m.chat.clone();
                if !title.is_empty() {
                    chat.name = title.into();
                } else if !m.is_group
                    && !m.from_me
                    && !m.name.is_empty()
                    && (chat.name.is_empty() || m.timestamp >= chat.timestamp)
                {
                    chat.name = m.name.clone();
                }
                if m.timestamp >= chat.timestamp {
                    chat.preview = m.summary();
                    chat.timestamp = m.timestamp;
                }
                if unread && !m.from_me {
                    chat.unread += 1;
                }
                chats.insert(addr, serde_json::to_vec(&chat)?.as_slice())?;
                messages.insert((addr, m.timestamp, id), serde_json::to_vec(m)?.as_slice())?;
                times.insert((addr, id), m.timestamp)?;
                wire.insert((addr, id), raw.as_slice())?;
                count += 1;
            }
        }
        tx.commit()?;
        Ok(count)
    }

    pub fn chats(&self) -> Result<Vec<Chat>> {
        let table = self.0.begin_read()?.open_table(CHATS)?;
        let mut items: Vec<Chat> = vec![];
        for entry in table.iter()? {
            items.push(serde_json::from_slice(entry?.1.value())?);
        }
        items.sort_by_key(|m| std::cmp::Reverse((m.pinned, m.timestamp)));
        Ok(items)
    }

    pub fn messages(
        &self,
        chat: &str,
        query: &str,
        limit: usize,
        starred: bool,
    ) -> Result<Vec<Message>> {
        let table = self.0.begin_read()?.open_table(MESSAGES)?;
        let mut items = vec![];
        let needle = query.trim().to_lowercase();
        for item in table
            .range((chat, i64::MIN, "")..(chat, i64::MAX, ""))?
            .rev()
        {
            let msg: Message = serde_json::from_slice(item?.1.value())?;
            if starred && !msg.starred {
                continue;
            }
            if !needle.is_empty()
                && ![&msg.text, &msg.name, &msg.filename, &msg.sender]
                    .iter()
                    .any(|s| s.to_lowercase().contains(&needle))
            {
                continue;
            }
            items.push(msg);
            if items.len() >= limit.clamp(1, 2000) {
                break;
            }
        }
        items.reverse();
        Ok(items)
    }

    pub fn get(&self, chat: &str, id: &str) -> Result<(Message, wa::Message)> {
        let tx = self.0.begin_read()?;
        let ts = tx
            .open_table(TIMES)?
            .get((chat, id))?
            .context("Message not found in this chat")?
            .value();
        let msg = tx
            .open_table(MESSAGES)?
            .get((chat, ts, id))?
            .context("Missing message")?;
        let raw = tx
            .open_table(WIRE)?
            .get((chat, id))?
            .context("Missing message body")?;
        Ok((
            serde_json::from_slice(msg.value())?,
            wa::Message::decode(&mut raw.value())?,
        ))
    }

    pub fn update(&self, chat: &str, id: &str, change: impl FnOnce(&mut Message)) -> Result<bool> {
        let tx = self.0.begin_write()?;
        {
            let times = tx.open_table(TIMES)?;
            let Some(ts) = times.get((chat, id))? else {
                return Ok(false);
            };
            let key = (chat, ts.value(), id);
            let mut table = tx.open_table(MESSAGES)?;
            let mut m: Message =
                serde_json::from_slice(table.get(key)?.context("Missing message")?.value())?;
            change(&mut m);
            table.insert(key, serde_json::to_vec(&m)?.as_slice())?;
        }
        tx.commit()?;
        Ok(true)
    }

    /// Keep the original key as a tombstone so a later history transfer cannot
    /// restore the revoked message. Scrub embedded quote bodies in the same commit.
    pub fn revoke(&self, event: &Message, alternate: Option<&str>) -> Result<Option<String>> {
        let chat = event.chat.as_str();
        let id = event.reply_to.as_str();
        let tx = self.0.begin_write()?;
        let path;
        {
            let times = tx.open_table(TIMES)?;
            let Some(ts) = times.get((chat, id))? else {
                return Ok(None);
            };
            let key = (chat, ts.value(), id);
            let mut table = tx.open_table(MESSAGES)?;
            let mut wire = tx.open_table(WIRE)?;
            let mut chats = tx.open_table(CHATS)?;
            let original: Message =
                serde_json::from_slice(table.get(key)?.context("Missing original")?.value())?;
            let elapsed = event.timestamp.saturating_sub(original.timestamp);
            if original.kind == "revoke"
                || original.from_me != event.from_me
                || (!event.from_me
                    && original.sender != event.sender
                    && Some(original.sender.as_str()) != alternate)
                || !(0..=72 * 3600).contains(&elapsed)
            {
                return Ok(None);
            }
            path = original.path;
            let tombstone = Message {
                chat: chat.into(),
                message_id: id.into(),
                sender: original.sender,
                timestamp: original.timestamp,
                from_me: original.from_me,
                is_group: original.is_group,
                kind: "revoke".into(),
                ..Default::default()
            };
            table.insert(key, serde_json::to_vec(&tombstone)?.as_slice())?;
            wire.remove((chat, id))?;
            let mut matching = Vec::new();
            for row in table.range((chat, i64::MIN, "")..(chat, i64::MAX, ""))? {
                let reply: Message = serde_json::from_slice(row?.1.value())?;
                if reply.reply_to == id {
                    matching.push(reply);
                }
            }
            for mut reply in matching {
                let reply_id = reply.message_id.as_str();
                reply.quote.clear();
                table.insert(
                    (chat, reply.timestamp, reply_id),
                    serde_json::to_vec(&reply)?.as_slice(),
                )?;
                let mut body = wire
                    .get((chat, reply_id))?
                    .and_then(|v| wa::Message::decode(&mut v.value()).ok());
                if let Some(msg) = body.take() {
                    let mut base = msg.get_base_message().clone();
                    if let Some(mut ctx) = base.context_info().cloned() {
                        ctx.quoted_message = MessageField::none();
                        base.set_context_info(ctx);
                    }
                    wire.insert((chat, reply_id), base.encode_to_vec().as_slice())?;
                }
            }
            let mut item: Chat =
                serde_json::from_slice(chats.get(chat)?.context("Missing chat")?.value())?;
            if item.timestamp == original.timestamp {
                item.preview = tombstone.summary();
            }
            chats.insert(chat, serde_json::to_vec(&item)?.as_slice())?;
        }
        tx.commit()?;
        Ok(Some(path))
    }

    pub fn update_chat(&self, chat: &str, change: impl FnOnce(&mut Chat)) -> Result<()> {
        let tx = self.0.begin_write()?;
        {
            let mut table = tx.open_table(CHATS)?;
            let mut item: Chat = table
                .get(chat)?
                .map(|v| serde_json::from_slice(v.value()))
                .transpose()?
                .unwrap_or_default();
            item.chat = chat.into();
            change(&mut item);
            table.insert(chat, serde_json::to_vec(&item)?.as_slice())?;
        }
        tx.commit()?;
        Ok(())
    }
}
