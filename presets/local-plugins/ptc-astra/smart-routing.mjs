import { createHash } from 'node:crypto';

// Only a real user input starts a new scope. Runtime reminders and child
// completions may arrive in separate turns of the same task.
const tasks = new WeakMap();
const roles = [
  ['economics', /марж|скидк|прибыл|безубыточ|рентабель|margin|profit|break.even/iu, 'экономика и порог окупаемости'],
  ['statistics', /конверси|контрол[еяь]|значимост|доверительн|рандомиз|случайн\S* назнач|confidence interval|conversion/iu, 'эффект и статистическая неопределённость'],
  ['evidence', /истори[яию]|ограничени[яй] вывод|причинност|границ[ыау] вывод|первичн\S* источник|causality|source verification/iu, 'проверка доказательств и границ вывода'],
  ['data', /качест\S* данных|дубликат|пропуск\S* в данн|data quality|missing values/iu, 'качество данных'],
  ['implementation', /реализу|исправ[ьи]|доработ|implement|refactor/iu, 'реализация'],
  ['tests', /регресси|тест[ыа] (?:для|на)|юнит|unit tests?|regression/iu, 'тестовые сценарии'],
  ['review', /ревью|проверь код|code review|аудит кода/iu, 'независимое ревью'],
];

export function plan(text, limit) {
  if (/без (?:суб)?агент|не (?:делегируй(?!\s+(?:повторно|снова|дважды|одн|ту же|эт))|запускай (?:суб)?агент|используй (?:суб)?агент)|no subagents|do not delegate(?! again| twice)/iu.test(text))
    return { stop: true, hint: 'Пользователь запретил делегирование. Выполни задачу сам.' };
  const found = roles.filter(([, re]) => re.test(text));
  if (found.length < 2) return { hint: 'Нет уверенного разделения. Простую задачу выполни сам. Учитывай явный запрос о помощниках.' };
  const selected = found.slice(0, limit);
  const rest = found.slice(limit).map(x => x[2]);
  return { hint: 'План DSH по запросу. Если задачи независимы и пользователь не указал другой состав, делегируй отдельно: ' +
    selected.map(([id,, role]) => '[scope:' + id + '] ' + role).join(', ') +
    '. Начни prompt каждого помощника с указанной метки. Для разных объектов добавь к метке уникальный суффикс через дефис. Повторные вопросы направляй тому же помощнику.' +
    (rest.length ? ' Ведущий проверяет сам: ' + rest.join(', ') + '.' : '') };
}

export function begin(agent, messages) {
  const inputs = messages?.filter(m => m.source?.kind === 'user');
  if (!inputs?.length) return;
  const last = inputs.at(-1);
  if (last.id && tasks.get(agent)?.id === last.id) return;
  const text = inputs.flatMap(m => m.content ?? []).filter(p => p.type === 'text').map(p => p.text).join('\n');
  tasks.set(agent, { id: last.id, text, seen: new Map() });
}

export function hint(agent, limit) {
  const task = tasks.get(agent);
  return task ? plan(task.text, limit).hint : '';
}

export async function dispatchOnce(agent, args, next) {
  const task = tasks.get(agent);
  if (!task) return next();
  if (plan(task.text, 1).stop) throw new Error('Пользователь запретил делегирование.');
  const prompt = args?.prompt?.trim();
  if (!prompt) return next();
  const scope = prompt.match(/^\[scope:([\w.-]{1,80})\]/i)?.[1]?.toLowerCase();
  const body = scope ? prompt.slice(scope.length + 8).trim() : prompt;
  const keys = [createHash('sha256').update(body.replace(/\r\n/g, '\n')).digest('hex')];
  if (scope) keys.push('scope:' + scope);
  for (const key of keys) {
    if (task.seen.has(key)) throw new Error('Повтор поручения. Используй результат или отправь уточнение существующему агенту ' + task.seen.get(key));
  }
  // Caller serializes admissions. Rejections and failed starts are retryable.
  const result = await next();
  if (result?.kind !== 'error' && !result?.isError && result?.ok !== false)
    for (const key of keys) task.seen.set(key, result?.name ?? args.name ?? args.description ?? '');
  return result;
}
