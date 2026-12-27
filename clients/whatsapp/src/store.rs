//! Account-local message index. A transaction updates the timeline, deduplication key,
//! original protobuf for quotes/downloads, and chat preview together.
use std::path::Path;

use crate::content::without_quote;
use anyhow::{Context, Result, ensure};
use redb::{Database, ReadableDatabase, ReadableTable, TableDefinition};
use serde::{Deserialize, Serialize};
use whatsapp_rust::prelude::*;

const CHATS: TableDefinition<&str, &[u8]> = TableDefinition::new("chats");
const MESSAGES: TableDefinition<(&str, i64, &str), &[u8]> = TableDefinition::new("messages");
const TIMES: TableDefinition<(&str, &str), i64> = TableDefinition::new("times");
const WIRE: TableDefinition<(&str, &str), &[u8]> = TableDefinition::new("wire");
const ACCOUNT: TableDefinition<&str, &str> = TableDefinition::new("owner");
const PENDING: TableDefinition<(&str, &str), &[u8]> = TableDefinition::new("pending_revokes");

#[derive(Default, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct Chat {
    pub chat: String,
    pub name: String,
    pub preview: String,
    pub timestamp: i64,
    pub latest: String,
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
    pub unread: Option<bool>,
}

impl Message {
    fn can_revoke(&self, event: &Self, alternate: Option<&str>) -> bool {
        self.kind != "revoke"
            && self.from_me == event.from_me
            && (event.from_me
                || self.sender == event.sender
                || Some(self.sender.as_str()) == alternate)
            && (0..=72 * 3600).contains(&event.timestamp.saturating_sub(self.timestamp))
    }

    fn tombstone(&self) -> Self {
        Self {
            chat: self.chat.clone(),
            message_id: self.message_id.clone(),
            sender: self.sender.clone(),
            timestamp: self.timestamp,
            from_me: self.from_me,
            is_group: self.is_group,
            unread: Some(false),
            kind: "revoke".into(),
            ..Default::default()
        }
    }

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
        tx.open_table(PENDING)?;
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

    pub fn owner(&self) -> Result<String> {
        let tx = self.0.begin_read()?;
        Ok(tx
            .open_table(ACCOUNT)?
            .get("pn")?
            .context("Profile has no verified account")?
            .value()
            .to_owned())
    }

    pub fn insert(
        &self,
        rows: &[(Message, Vec<u8>)],
        title: &str,
        unread: bool,
    ) -> Result<(usize, Vec<Message>)> {
        let tx = self.0.begin_write()?;
        let mut count = 0;
        let mut recalls = Vec::new();
        {
            let mut chats = tx.open_table(CHATS)?;
            let mut messages = tx.open_table(MESSAGES)?;
            let mut times = tx.open_table(TIMES)?;
            let mut wire = tx.open_table(WIRE)?;
            let mut pending = tx.open_table(PENDING)?;
            for (m, raw) in rows {
                let addr = m.chat.as_str();
                let id = m.message_id.as_str();
                if id.is_empty() || times.get((addr, id))?.is_some() {
                    continue;
                }
                let mut item = m.clone();
                let revoke = pending
                    .remove((addr, id))?
                    .map(|v| serde_json::from_slice::<(Message, Option<String>)>(v.value()))
                    .transpose()?
                    .filter(|(e, alt)| m.can_revoke(e, alt.as_deref()));
                if let Some((event, _)) = revoke {
                    recalls.push(event);
                    item = m.tombstone();
                    scrub_replies(&mut messages, &mut wire, addr, id)?;
                } else {
                    let target = (addr, m.reply_to.as_str());
                    if !m.reply_to.is_empty()
                        && times.get(target)?.is_some()
                        && wire.get(target)?.is_none()
                    {
                        item.quote.clear();
                        let clean = without_quote(&wa::Message::decode(&mut raw.as_slice())?);
                        wire.insert((addr, id), clean.as_slice())?;
                    } else {
                        wire.insert((addr, id), raw.as_slice())?;
                    }
                    count += 1;
                }
                item.unread = Some(unread && !item.from_me && item.kind != "revoke");
                let m = &item;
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
                if (m.timestamp, id) >= (chat.timestamp, chat.latest.as_str()) {
                    chat.preview = m.summary();
                    chat.timestamp = m.timestamp;
                    chat.latest = id.into();
                }
                if m.unread == Some(true) {
                    chat.unread += 1;
                }
                chats.insert(addr, serde_json::to_vec(&chat)?.as_slice())?;
                messages.insert((addr, m.timestamp, id), serde_json::to_vec(m)?.as_slice())?;
                times.insert((addr, id), m.timestamp)?;
            }
        }
        tx.commit()?;
        Ok((count, recalls))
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
        self.select_messages(chat, query, limit, |m| !starred || m.starred)
    }

    pub fn unread(&self, chat: &str) -> Result<Vec<Message>> {
        self.select_messages(chat, "", 100, |m| {
            !m.from_me && m.kind != "revoke" && m.unread != Some(false)
        })
    }

    fn select_messages(
        &self,
        chat: &str,
        query: &str,
        limit: usize,
        keep: impl Fn(&Message) -> bool,
    ) -> Result<Vec<Message>> {
        let table = self.0.begin_read()?.open_table(MESSAGES)?;
        let mut items = vec![];
        let needle = query.trim().to_lowercase();
        for item in table
            .range((chat, i64::MIN, "")..(chat, i64::MAX, ""))?
            .rev()
        {
            let msg: Message = serde_json::from_slice(item?.1.value())?;
            if !keep(&msg) {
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
            if m.kind == "revoke" {
                return Ok(false);
            }
            change(&mut m);
            table.insert(key, serde_json::to_vec(&m)?.as_slice())?;
        }
        tx.commit()?;
        Ok(true)
    }

    pub fn mark_read(&self, chat: &str, ids: &[String]) -> Result<()> {
        let tx = self.0.begin_write()?;
        {
            let times = tx.open_table(TIMES)?;
            let mut messages = tx.open_table(MESSAGES)?;
            let mut chats = tx.open_table(CHATS)?;
            let Some(mut item) = chats
                .get(chat)?
                .map(|v| serde_json::from_slice::<Chat>(v.value()))
                .transpose()?
            else {
                return Ok(());
            };
            for id in ids {
                let Some(ts) = times.get((chat, id.as_str()))? else {
                    continue;
                };
                let key = (chat, ts.value(), id.as_str());
                let mut m: Message =
                    serde_json::from_slice(messages.get(key)?.context("Missing message")?.value())?;
                if !m.from_me && m.kind != "revoke" && m.unread != Some(false) {
                    m.unread = Some(false);
                    item.unread = item.unread.saturating_sub(1);
                    messages.insert(key, serde_json::to_vec(&m)?.as_slice())?;
                }
            }
            chats.insert(chat, serde_json::to_vec(&item)?.as_slice())?;
        }
        tx.commit()?;
        Ok(())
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
            let ts = times.get((chat, id))?.map(|v| v.value());
            drop(times);
            let Some(ts) = ts else {
                tx.open_table(PENDING)?.insert(
                    (chat, id),
                    serde_json::to_vec(&(event, alternate))?.as_slice(),
                )?;
                tx.commit()?;
                return Ok(None);
            };
            let key = (chat, ts, id);
            let mut table = tx.open_table(MESSAGES)?;
            let mut wire = tx.open_table(WIRE)?;
            let mut chats = tx.open_table(CHATS)?;
            let original: Message =
                serde_json::from_slice(table.get(key)?.context("Missing original")?.value())?;
            if !original.can_revoke(event, alternate) {
                return Ok(None);
            }
            let tombstone = original.tombstone();
            path = original.path;
            table.insert(key, serde_json::to_vec(&tombstone)?.as_slice())?;
            wire.remove((chat, id))?;
            scrub_replies(&mut table, &mut wire, chat, id)?;
            let mut item: Chat =
                serde_json::from_slice(chats.get(chat)?.context("Missing chat")?.value())?;
            if item.latest == id || (item.latest.is_empty() && item.timestamp == original.timestamp)
            {
                item.preview = tombstone.summary();
            }
            if original.unread == Some(true) {
                item.unread = item.unread.saturating_sub(1);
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

fn scrub_replies(
    table: &mut redb::Table<'_, (&str, i64, &str), &[u8]>,
    wire: &mut redb::Table<'_, (&str, &str), &[u8]>,
    chat: &str,
    id: &str,
) -> Result<()> {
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
        let body = wire
            .get((chat, reply_id))?
            .map(|v| wa::Message::decode(&mut v.value()))
            .transpose()?;
        if let Some(body) = body {
            wire.insert((chat, reply_id), without_quote(&body).as_slice())?;
        }
    }
    Ok(())
}
