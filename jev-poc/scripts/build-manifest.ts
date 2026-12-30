/**
 * quiz_data/{batch}/questions.csv を全バッチ分まとめて読み、jev-poc 用の manifest.jev-poc.json を生成する。
 *
 * 凍結 poc/ の manifest.json とは出力先を分ける。音声なし行の扱いで
 * 片方の manifest を壊さないため。
 */
import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { collectEntries } from './manifestCore';

const repoRoot = fileURLToPath(new URL('../..', import.meta.url));
const quizDataDir = join(repoRoot, 'quiz_data');
const manifestPath = join(quizDataDir, 'manifest.jev-poc.json');

try {
  const entries = collectEntries(quizDataDir);
  writeFileSync(manifestPath, `${JSON.stringify(entries, null, 2)}\n`, 'utf8');
  console.log(`[manifest] ${entries.length} 問を ${manifestPath} に書き出しました`);
  for (const entry of entries) {
    const tag = entry.hasAudio ? '' : ' (音声なし)';
    console.log(`  - ${entry.id}: ${entry.answers.join(' / ')}${tag}`);
  }
} catch (error) {
  console.error(`[manifest] ${error instanceof Error ? error.message : String(error)}`);
  process.exit(1);
}
