#!/usr/bin/env python3
"""Add two-step consultation correction to an installed consultation-ID inquiry."""
from pathlib import Path
from datetime import datetime
import sys, subprocess, shutil

root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path('/root/rune-bot')
rc = root/'reply-checker.js'; sv = root/'server.js'; module=root/'consultation-review-state.js'
for p in (rc, sv):
    if not p.is_file(): sys.exit(f'必要なファイルがありません: {p}')
oldrc=rc.read_text(encoding='utf-8'); oldsv=sv.read_text(encoding='utf-8')
if 'async function inquireFirstConsultation(' not in oldrc or 'const consultationIdMatch = text.match(' not in oldsv:
    sys.exit('前回の相談ID照会機能が見つかりません。元ファイルは変更しません。')
if 'async function overwriteFirstConsultation(' in oldrc or "require('./consultation-review-state')" in oldsv:
    sys.exit('今回の訂正機能は適用済みの可能性があります。二重追加を防ぐため中止しました。')
if module.exists(): sys.exit(f'{module.name} が既にあります。上書きせず中止しました。')

MOD = r'''"use strict";
const fs = require('fs');
const path = require('path');
const FILE = path.join(__dirname, 'data', 'consultation-review-state.json');
const EXPIRY_MS = 60 * 60 * 1000;
function load() {
  if (!fs.existsSync(FILE)) return null;
  const s = JSON.parse(fs.readFileSync(FILE, 'utf8'));
  if (!s || typeof s !== 'object') throw new Error('相談確認stateの形式が不正です');
  if (!Number.isFinite(Date.parse(s.createdAt)) || Date.now() - Date.parse(s.createdAt) > EXPIRY_MS) {
    clear(); return null;
  }
  return s;
}
function save(s) {
  fs.mkdirSync(path.dirname(FILE), {recursive:true});
  const tmp = FILE + '.' + process.pid + '.tmp';
  fs.writeFileSync(tmp, JSON.stringify(s, null, 2), 'utf8');
  fs.renameSync(tmp, FILE);
}
function clear() { try { fs.unlinkSync(FILE); } catch(e) { if(e.code !== 'ENOENT') throw e; } }
module.exports = {load, save, clear};
'''

RCSOURCE = r'''// =============================================
// 相談ID専用：%userFree1%の確認済み訂正・保存
// 既存のニックネーム保存とは別画面・別ボタン
// =============================================
async function overwriteFirstConsultation(uid, kid, oldValue, newValue, notice = sendLine) {
  uid = String(uid || '').trim();
  kid = String(kid || '').trim();
  newValue = String(newValue || '').trim();
  oldValue = String(oldValue || '').trim();
  if (kid !== '12646' || !/^\d+$/.test(uid) || !newValue) {
    await notice('【相談上書き失敗】会員IDまたは訂正文が不正です');
    return false;
  }
  if (DRY_RUN) {
    await notice(`【DRY RUN】UID：${uid}\n管理画面への上書きは実施しませんでした`);
    return false;
  }
  let verified = false;
  await withTargetConversationByUidKid(uid, kid, notice, async ({supportPage}) => {
    const frame = supportPage.frame({name:'ope_main'});
    if (!frame) throw new Error('ope_mainフレームがありません');
    const url = new URL(frame.url());
    if (url.searchParams.get('k_id') !== kid || url.searchParams.get('u_id') !== uid)
      throw new Error('対象会員UID/KIDが一致しません');

    // 上書き前に、初回相談という条件が維持されているか再確認
    const history = await analyzeMessagesFromRirekiHistory(supportPage);
    if (history?.reason !== '履歴100件ページにも鑑定士メッセージなし')
      throw new Error(`鑑定士送信履歴なしを確認できません: ${history?.reason || '履歴取得失敗'}`);

    const detailLink = frame.locator(
      `a[href*="mg_kyoseitaikai.php"][href*="ken_id=${uid}"]`
    ).first();
    await detailLink.waitFor({state:'attached', timeout:10000});
    const detailHref = await detailLink.getAttribute('href');
    if (!detailHref) throw new Error('会員詳細リンクがありません');
    const detailUrl = new URL(detailHref.replace(/&amp;/g,'&'), frame.url()).href;
    const detailPage = await supportPage.context().newPage();
    try {
      await detailPage.goto(detailUrl, {waitUntil:'domcontentloaded'});
      const uniqueLink = detailPage.locator(
        `a[href*="mg_charaUserUniqueSetting.php"][href*="cid=12646"][href*="uid=${uid}"]`
      ).first();
      await uniqueLink.waitFor({state:'attached', timeout:15000});
      const uniqueHref = await uniqueLink.getAttribute('href');
      if (!uniqueHref) throw new Error('ユニーク情報設定リンクがありません');
      const uniqueUrl = new URL(uniqueHref.replace(/&amp;/g,'&'), detailPage.url()).href;
      await detailPage.goto(uniqueUrl, {waitUntil:'domcontentloaded'});
      const input = detailPage.locator('input[name="freeArea[1]"]');
      await input.waitFor({state:'attached', timeout:15000});
      if (await input.count() !== 1) throw new Error('freeArea[1]が一意に見つかりません');
      const existing = (await input.inputValue()).trim();
      if (existing !== oldValue) {
        throw new Error('照会時から登録内容が変更されています。相談IDを再実行して確認してください');
      }
      const maxLength = await input.evaluate(el => el.maxLength);
      if (maxLength > -1 && newValue.length > maxLength)
        throw new Error(`訂正文が入力欄の最大${maxLength}文字を超えています`);
      await input.fill(newValue);
      const button = detailPage.locator('input[type="submit"][name="memo_henko"]');
      if (await button.count() !== 1) throw new Error('ユニーク情報の保存ボタンを一意に特定できません');
      await button.click();
      await detailPage.goto(uniqueUrl, {waitUntil:'domcontentloaded'});
      const again = detailPage.locator('input[name="freeArea[1]"]');
      await again.waitFor({state:'attached', timeout:15000});
      if ((await again.inputValue()).trim() !== newValue)
        throw new Error('上書き後の再取得値が一致しません。保存完了と判定できません');

      // 手動訂正済みは、その後の自動巡回による再要約上書きを禁止
      const state = readFirstConsultationState();
      const key = `${uid}|12646`;
      const entry = state[key] || {};
      state[key] = {...entry, summary:newValue, manualOverride:true,
        updatedAt:new Date().toISOString()};
      const temp = `${FIRST_CONSULTATION_STATE_FILE}.${process.pid}.tmp`;
      fs.writeFileSync(temp, JSON.stringify(state, null, 2), 'utf8');
      fs.renameSync(temp, FIRST_CONSULTATION_STATE_FILE);
      verified = true;
      await notice(`【相談内容の更新完了】\nUID：${uid}\n%userFree1%を上書きし、保存値を再確認しました。\n\n【登録内容】\n${newValue}\n\n※鑑定士からの返信はまだ送信していません。`);
      console.log(`[CONSULTATION-UPDATE] uid=${uid} kid=${kid} 保存・再取得確認済み`);
    } finally {
      await detailPage.close().catch(()=>{});
    }
  }, '相談内容上書き');
  return verified;
}
'''

SVSOURCE = r'''  // ============================================
  // 相談IDの確認・訂正・上書き（LINE限定）
  // 通常返信待ちへの転送より後に配置して競合を避ける
  // ============================================
  if (source === 'LINE' && (
    text === 'そのまま' || text === 'スキップ' || text === 'キャンセル' ||
    text === '上書きする' || text.startsWith('訂正#')
  )) {
    const session = consultationReviewState.load();
    if (session) {
      if (session.stage === 'saving')
        return reply('【相談確認】上書き保存中です。結果通知をご確認ください。');
      const {uid, kid} = session;
      if (text === 'スキップ') {
        consultationReviewState.clear();
        consultationQueue.setStatus(uid, kid, 'pending');
        return reply(`【相談確認を中断】UID：${uid}\n相談一覧には残しています。`);
      }
      if (text === 'そのまま') {
        if (session.stage !== 'review')
          return reply('【相談確認】まず「キャンセル」で訂正確認を戻してください');
        consultationQueue.setStatus(uid, kid, 'reply_ready');
        consultationReviewState.clear();
        return reply(`【相談内容の確認完了】\nUID：${uid}\n%userFree1%は変更していません。\n\n【確定内容】\n${session.oldValue || '（未登録）'}\n\n※返信文章のプレビュー・送信機能は次段階で追加します。`);
      }
      if (text.startsWith('訂正#')) {
        if (session.stage !== 'review' && session.stage !== 'confirm')
          return reply('【相談確認】この状態では訂正できません');
        const proposed = text.slice('訂正#'.length).trim();
        if (!proposed || proposed.length > 1000)
          return reply('【相談確認】訂正文を1〜1000文字で入力してください');
        if (proposed === session.oldValue)
          return reply('【相談確認】現在の登録内容と同じです。「そのまま」を選択できます。');
        consultationReviewState.save({...session, stage:'confirm', proposed});
        return reply([
          '【相談内容の訂正確認】', `UID：${uid}`, '',
          '【現在の登録内容】', session.oldValue || '（未登録）', '',
          '【変更後の登録内容】', proposed, '',
          'この内容で%userFree1%を上書きしますか？',
          '「上書きする」／「キャンセル」／「スキップ」'
        ].join('\n'));
      }
      if (text === 'キャンセル') {
        consultationReviewState.save({...session, stage:'review', proposed:null});
        return reply('【相談訂正をキャンセル】\n元の内容に戻しました。\n「そのまま」「訂正#文章」「スキップ」から選択してください。');
      }
      if (text === '上書きする') {
        if (session.stage !== 'confirm' || !session.proposed)
          return reply('【相談確認】先に「訂正#文章」で訂正文を指定してください');
        consultationReviewState.save({...session, stage:'saving'});
        const task = rc.overwriteFirstConsultation(
          uid, kid, session.oldValue, session.proposed, rcSendLine
        );
        task.then(ok => {
          if (ok) {
            consultationQueue.setStatus(uid, kid, 'reply_ready');
          } else {
            rcSendLine(`【相談確認】UID：${uid}\n上書きは完了していません。必要なら「相談ID」を再実行してください。`).catch(console.error);
          }
          consultationReviewState.clear();
        }).catch(err => {
          console.error('[CONSULTATION-UPDATE]', err);
          consultationReviewState.clear();
          rcSendLine(`【相談上書きエラー】UID：${uid}\n${err.message}`).catch(console.error);
        });
        return reply(`【相談内容の上書き受付】UID：${uid}\n管理画面への保存と再確認を実行します。`);
      }
    }
  }

'''

newrc=oldrc; newsv=oldsv
# Add module imports
rcanchor="const generatedQueue = require('./generated-queue');"
if newrc.count(rcanchor)!=1: sys.exit('reply-checkerのimport位置を特定できません')
newrc=newrc.replace(rcanchor, rcanchor+"\nconst consultationReviewState = require('./consultation-review-state');",1)
svanchor="const consultationQueue = require('./consultation-queue');"
if newsv.count(svanchor)!=1: sys.exit('server.jsに相談一覧のimportが見つかりません')
newsv=newsv.replace(svanchor,svanchor+"\nconst consultationReviewState = require('./consultation-review-state');",1)
# Inquiry write session after successful fetched value, within previous injected function
begin=newrc.find('async function inquireFirstConsultation(')
end=newrc.find('\nif (require.main === module)',begin)
if begin==-1 or end==-1: sys.exit('照会関数の範囲を特定できません')
section=newrc[begin:end]
anchor="        value = (await input.inputValue()).trim();"
if section.count(anchor)!=1: sys.exit('照会関数内の現在値取得を一意に見つけられません')
# Store session only after successfully read; before sending notification
needle="      const original = userTexts.map((t, i) =>"
if section.count(needle)!=1: sys.exit('照会結果メッセージの位置を特定できません')
section=section.replace(needle, """      // LINE照会結果に紐づけた訂正待ち状態を作る
      consultationReviewState.save({
        uid, kid, userName, stage:'review', oldValue:value,
        proposed:null, createdAt:new Date().toISOString()
      });
"""+needle,1)
oldtail="        '', '※これは照会のみです。登録変更・返信送信は行っていません。'"
newtail="""        '', '【操作方法】',
        '「そのまま」：現在の内容を確定',
        '「訂正#文章」：上書きしたい文章を入力',
        '「スキップ」：今回の確認を中断',
        '', '※照会時点では登録変更・返信送信は行っていません。'"""
if section.count(oldtail)!=1: sys.exit('既存の照会末尾が一致しません')
section=section.replace(oldtail,newtail,1)
newrc=newrc[:begin]+section+newrc[end:]
# Preserve manually corrected data from auto-summary refresh
stateanchor="  const state = readFirstConsultationState();\n  if (state[key]?.hash === hash) {"
if newrc.count(stateanchor)!=1: sys.exit('saveFirstConsultationのstate位置を特定できません')
newrc=newrc.replace(stateanchor, """  const state = readFirstConsultationState();
  if (state[key]?.manualOverride === true) {
    console.log(`[CONSULTATION] uid=${uid} 人手訂正済みのため再要約上書きを禁止`);
    return true;
  }
  if (state[key]?.hash === hash) {""",1)
# append write function just before main invocation, after inq
function_anchor='\nif (require.main === module) {'
if newrc.count(function_anchor)!=1: sys.exit('返信確認exportsの前方位置が見つかりません')
newrc=newrc.replace(function_anchor,'\n'+RCSOURCE+function_anchor,1)
exportanchor='module.exports = {'
if newrc.count(exportanchor)!=1: sys.exit('reply-checkerのexports位置が見つかりません')
newrc=newrc.replace(exportanchor,exportanchor+'\n  overwriteFirstConsultation,',1)
# Handle controls after global waiting but before excluded commands
svmarker="  // ─── 「返信対象外チェック」"
if newsv.count(svmarker)!=1: sys.exit('server.jsのコマンド挿入位置が見つかりません')
newsv=newsv.replace(svmarker,SVSOURCE+svmarker,1)
# candidate syntax check in isolated files
for name,content in [(rc.name,newrc),(sv.name,newsv),(module.name,MOD)]:
    temp = root/f'.{name}.review-check.js'
    try:
        temp.write_text(content, encoding='utf-8')
        ck=subprocess.run(['node','--check',str(temp)], capture_output=True,text=True)
        if ck.returncode: sys.exit(f'{name}構文エラー。元ファイルは変更していません:\n{ck.stderr}')
    finally: temp.unlink(missing_ok=True)
backup=root/'backups'/('consultation_review_'+datetime.now().strftime('%Y%m%d_%H%M%S'))
backup.mkdir(parents=True, exist_ok=False)
shutil.copy2(rc,backup/rc.name); shutil.copy2(sv,backup/sv.name)
rc.write_text(newrc,encoding='utf-8'); sv.write_text(newsv,encoding='utf-8'); module.write_text(MOD,encoding='utf-8')
print('訂正・上書き機能を追加しました。バックアップ:', backup)
print('次: node --check reply-checker.js && node --check server.js && node --check consultation-review-state.js')
print('問題なければ: pm2 restart rune-server')
