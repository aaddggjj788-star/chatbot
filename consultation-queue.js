'use strict';

const fs = require('fs');
const path = require('path');

const FILE = path.join(
  __dirname,
  'data',
  'consultation-queue.json'
);

function load() {
  if (!fs.existsSync(FILE)) return {};

  const content = fs.readFileSync(FILE, 'utf8').trim();

  if (!content) {
    return {};
  }

  return JSON.parse(content);
}

function save(data) {
  fs.mkdirSync(path.dirname(FILE), {
    recursive: true
  });

  const temp = FILE + '.tmp';

  fs.writeFileSync(
    temp,
    JSON.stringify(data, null, 2),
    'utf8'
  );

  fs.renameSync(temp, FILE);
}

function upsert(item) {
  const data = load();
  const key = `${item.kid}:${item.uid}`;

  const old = data[key] || {};

  data[key] = {
    ...old,
    ...item,
    uid: String(item.uid),
    kid: String(item.kid),
    status:
      old.status === 'sent'
        ? 'sent'
        : (item.status || old.status || 'pending'),
    updatedAt: new Date().toISOString()
  };

  save(data);

  return data[key];
}

function list() {
  return Object.values(load())
    .filter(item =>
      item.status !== 'sent'
    )
    .sort((a, b) =>
      (a.updatedAt || '').localeCompare(b.updatedAt || '')
    );
}

function get(uid, kid) {
  const data = load();
  return data[`${kid}:${uid}`] || null;
}

function setStatus(uid, kid, status) {
  const data = load();
  const key = `${kid}:${uid}`;

  if (!data[key]) return false;

  data[key].status = status;
  data[key].updatedAt = new Date().toISOString();

  save(data);
  return true;
}

module.exports = {
  upsert,
  list,
  get,
  setStatus
};
