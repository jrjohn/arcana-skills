// 劇本：改這裡就好。旁白改了要重錄；標題改了不用
// clock：顯示在上面的時間點（沒有就不放）；st：右邊的小標籤，用 BADGE 的哪一個（不寫就沒有）
export const META = { title: '片名', sub: '一句話說這支在講什麼' };
export const BADGE = { ok: ['✓ 有幫上', 'good'], no: ['✗ 沒有', 'bad'], mid: ['沒用到', ''] };
export const SCENES = [
  { id: 'intro', title: '今天發生什麼事', lines: ['早上九點，同事的印表機，印不出來。', '我們來看看，AI 怎麼幫忙。'] },
  { id: 'ask', clock: '09:00', title: 'AI 先問，再動手', st: 'ok', lines: ['AI 先去找以前的紀錄。', '三個月前，也發生過一次。'] },
  { id: 'fix', clock: '09:04', title: '照著以前的做法', st: 'ok', lines: ['那一次，是紙匣沒有關好。', '推進去，就可以印了。'] },
  { id: 'all', title: '整張圖', lines: ['先找回紀錄，再回答。這就是今天的重點。'] },
];
export const GAP = { lead: 2.2, line: .5, scene: 1.7, tail: 4 }; // 秒：開頭、句和句、幕和幕、最後
export const END = { title: '片尾大標', lead: '一句重點', lines: ['第一句', '第二句'] };
