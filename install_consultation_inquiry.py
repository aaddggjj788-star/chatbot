#!/usr/bin/env python3
"""12646相談IDの読み取り専用照会機能を既存rune-botへ追加する。"""
from pathlib import Path
import re, shutil, subprocess, sys
from datetime import datetime

ROOT=Path('/root/rune-bot') if len(sys.argv)==1 else Path(sys.argv[1]).resolve()
rc=ROOT/'reply-checker.js'
sv=ROOT/'server.js'
if not rc.is_file() or not sv.is_file():
    sys.exit(f'対象ファイルがありません: {rc} / {sv}')

RJS=r'''// ============================================
// 初回相談：相談IDから原文とfreeArea[1]を読み取り専用で照会
// この関数は送信・更新を行わない
// ============================================
async function inquireFirstConsultation(uid, kid, notice = sendLine) {
  uid = String(uid || '').trim();
  kid = String(kid || '').trim();
  if (kid !== '12646' || !/^\d+$/.test(uid)) {
    await notice('【相談照会エラー】対象はKID 12646の数値UIDのみです');
    return;
  }

  await withTargetConversationByUidKid(
    uid, kid, notice,
    async ({ supportPage, userName }) => {
      const frame = supportPage.frame({ name: 'ope_main' });
      if (!frame) throw new Error('ope_mainフレームがありません');

      // 異なる会員画面を読み出さないため、会員IDを再検証
      const currentUrl = new URL(frame.url());
      if (currentUrl.searchParams.get('k_id') !== kid ||
          currentUrl.searchParams.get('u_id') !== uid) {
        throw new Error('対象会員UID/KIDが一致しません');
      }

      // 本当に鑑定士からの返信がない状態か100件履歴で再確認
      const history = await analyzeMessagesFromRirekiHistory(supportPage);
      if (!history ||
          history.reason !== '履歴100件ページにも鑑定士メッセージなし') {
        await notice(
          `【相談照会中止】UID：${uid}\n` +
          '鑑定士の送信履歴なしを確認できません。\n' +
          `履歴判定：${history?.reason || '取得失敗'}\n` +
          '誤った初回返信を防ぐため、この会員の確認を中止しました。'
        );
        return;
      }

      const userTexts = (history.firstConsultationUserTexts || [])
        .map(t => cleanAiConversationText(String(t || '')))
        .filter(Boolean)
        .reverse(); // 古い順に表示

      if (!userTexts.length) {
        await notice(`【相談照会中止】UID：${uid}\nユーザー原文を取得できませんでした`);
        return;
      }

      // 自動要約保存処理と同じ経路でユニーク情報設定を開く
      const detailLink = frame.locator(
        `a[href*="mg_kyoseitaikai.php"][href*="ken_id=${uid}"]`
      ).first();
      await detailLink.waitFor({ state: 'attached', timeout: 10000 });
      const detailHref = await detailLink.getAttribute('href');
      if (!detailHref) throw new Error('会員詳細リンクを取得できません');
      const detailUrl = new URL(detailHref.replace(/&amp;/g, '&'), frame.url()).href;
      const detailPage = await supportPage.context().newPage();
      let value = '';
      try {
        await detailPage.goto(detailUrl, { waitUntil: 'domcontentloaded' });
        const uniqueLink = detailPage.locator(
          `a[href*="mg_charaUserUniqueSetting.php"][href*="cid=12646"][href*="uid=${uid}"]`
        ).first();
        await uniqueLink.waitFor({ state: 'attached', timeout: 15000 });
        const uniqueHref = await uniqueLink.getAttribute('href');
        if (!uniqueHref) throw new Error('ユニーク情報設定リンクを取得できません');
        const uniqueUrl = new URL(uniqueHref.replace(/&amp;/g, '&'), detailPage.url()).href;
        await detailPage.goto(uniqueUrl, { waitUntil: 'domcontentloaded' });
        const input = detailPage.locator('input[name="freeArea[1]"]');
        await input.waitFor({ state: 'attached', timeout: 15000 });
        if (await input.count() !== 1) throw new Error('freeArea[1]を一意に特定できません');
        value = (await input.inputValue()).trim();
      } finally {
        await detailPage.close().catch(() => {});
      }

      const original = userTexts.map((t, i) => `【${i + 1}通目】\n${t}`).join('\n\n');
      const message = [
        '【初回相談内容の照会】',
        `ユーザー名：${userName}`,
        `UID：${uid}`,
        `KID：${kid}`,
        `ユーザー原文：${userTexts.length}通`,
        '', '【ユーザーメッセージ原文】',
        original,
        '', '【現在の%userFree1%】',
        value || '（未登録）',
        '', '※これは照会のみです。登録変更・返信送信は行っていません。'
      ].join('\n');

      // LINEテキストの文字数上限に余裕を持って分割。長い会話も欠落させない。
      const maxChars = 3500;
      const count = Math.ceil(message.length / maxChars);
      for (let i = 0; i < count; i++) {
        const part = message.slice(i * maxChars, (i + 1) * maxChars);
        await notice(count > 1 ? `【相談照会 ${i + 1}/${count}】\n${part}` : part);
      }
      console.log(`[CONSULTATION-INQUIRY] uid=${uid} kid=${kid} 原文${userTexts.length}通・保存値取得`);
    },
    '初回相談照会'
  );
}
'''

SJS=r'''  // ============================================
  // 相談ID：会員原文と%userFree1%を照会（更新・送信なし）
  // ============================================
  const consultationIdMatch = text.match(/^相談ID[:：]\s*(\d+)$/);
  if (consultationIdMatch) {
    if (source !== 'LINE') {
      return reply('相談ID照会は現在LINEからのみ利用できます');
    }
    const index = Number(consultationIdMatch[1]);
    const snapshotFile = path.join(__dirname, 'data', 'consultation-list-index.json');
    let snapshot;
    try {
      snapshot = JSON.parse(fs.readFileSync(snapshotFile, 'utf8'));
    } catch (e) {
      return reply('【相談ID】最初に「相談一覧」を実行してください');
    }
    const selected = snapshot[index - 1];
    if (!selected) return reply(`【相談ID】番号${index}は一覧にありません`);
    const current = consultationQueue.get(selected.uid, selected.kid);
    if (!current || current.status === 'sent') {
      return reply('【相談ID】対象会員は確認待ちリストに存在しません');
    }
    if (String(selected.kid) !== '12646') {
      return reply('【相談ID】現在はKID 12646のみ対応しています');
    }
    // LINE replyTokenの期限切れを避け、受付だけ即時返答する
    const task = rc.inquireFirstConsultation(selected.uid, selected.kid, rcSendLine);
    task.catch(e => {
      console.error('[CONSULTATION-INQUIRY]', e);
      rcSendLine(`【相談照会エラー】UID：${selected.uid}\n${e.message}`).catch(console.error);
    });
    return reply(`【相談ID:${index}】UID：${selected.uid} の照会を開始しました`);
  }

'''

old_rc=rc.read_text('utf-8')
old_sv=sv.read_text('utf-8')
new_rc,new_sv=old_rc,old_sv
if 'async function inquireFirstConsultation(' not in new_rc:
    anchor='if (require.main === module) {'
    if new_rc.count(anchor)!=1:
        sys.exit('reply-checker.jsの関数追加位置を一意に特定できません')
    new_rc=new_rc.replace(anchor, RJS+'\n'+anchor,1)
    export_anchor='module.exports = {'
    if new_rc.count(export_anchor)!=1: sys.exit('reply-checker.jsのexportsを特定できません')
    new_rc=new_rc.replace(export_anchor, export_anchor+'\n  inquireFirstConsultation,',1)

# server.js 既存の相談一覧に「番号->UID/KID」対応表を保存する処理を追加。
if 'consultation-list-index.json' not in new_sv:
    marker="if (text === '相談一覧') {"
    pos=new_sv.find(marker)
    if pos==-1:
        sys.exit('server.jsに「相談一覧」が見つかりません。先に既存の相談一覧コマンドを確認してください。')
    pos2=new_sv.find('const items = consultationQueue.list();',pos)
    if pos2==-1 or pos2-pos>350:
        sys.exit('server.jsの「相談一覧」内のitems取得が見つかりません')
    insert='''\n    // この一覧番号とUIDの対応を固定する（巡回による番号ずれ対策）
    const snapshotPath = path.join(__dirname, 'data', 'consultation-list-index.json');
    fs.mkdirSync(path.dirname(snapshotPath), { recursive: true });
    const snapshotTemp = `${snapshotPath}.${process.pid}.tmp`;
    fs.writeFileSync(snapshotTemp, JSON.stringify(items.map(x => ({ uid: String(x.uid), kid: String(x.kid) })), null, 2));
    fs.renameSync(snapshotTemp, snapshotPath);
'''
    pos2+=len('const items = consultationQueue.list();')
    new_sv=new_sv[:pos2]+insert+new_sv[pos2:]

# Command handler is inserted after the general waiting-input redirection, before existing excluded command.
if 'const consultationIdMatch = text.match(' not in new_sv:
    marker="if (text === '返信対象外チェック') {"
    pos=new_sv.find(marker)
    if pos==-1: sys.exit('server.jsの「返信対象外チェック」判定が見つかりません')
    new_sv=new_sv[:pos]+SJS+new_sv[pos:]

if "const consultationQueue = require('./consultation-queue');" not in new_sv:
    anchor="const generatedQueue = require('./generated-queue');"
    if anchor not in new_sv: sys.exit('server.jsにgeneratedQueue importが見つかりません')
    new_sv=new_sv.replace(anchor, anchor+"\nconst consultationQueue = require('./consultation-queue');",1)

if new_sv==old_sv and new_rc==old_rc:
    print('すでに適用済みです。変更しません。')
    sys.exit(0)

# temp candidates syntax checked before original modification
for name,txt in [('reply-checker.js',new_rc),('server.js',new_sv)]:
    tmp=ROOT/(name+'.consultation-check.tmp.js')
    try:
        tmp.write_text(txt,'utf-8')
        result=subprocess.run(['node','--check',str(tmp)],capture_output=True,text=True)
        if result.returncode:
            sys.exit(f'{name}構文検査に失敗。元ファイルは変更しません。\n{result.stderr}')
    finally:
        tmp.unlink(missing_ok=True)

backup=ROOT/'backups'/('consultation_inquiry_'+datetime.now().strftime('%Y%m%d_%H%M%S'))
backup.mkdir(parents=True,exist_ok=False)
shutil.copy2(rc,backup/rc.name)
shutil.copy2(sv,backup/sv.name)
rc.write_text(new_rc,'utf-8')
sv.write_text(new_sv,'utf-8')
print('追加完了。元ファイルのバックアップ:',backup)
print('確認: node --check reply-checker.js && node --check server.js')
print('次: pm2 restart rune-server  ※現行のPM2プロセス名を確認してください')
