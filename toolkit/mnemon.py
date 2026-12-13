"""Edit only the verified fields of an existing Mnemon 0.5.52 declaration."""
import json
import yaml


def mapping(node):
    if not isinstance(node, yaml.MappingNode):
        raise ValueError("Неизвестная структура Mnemon.")
    result = {}
    for key, value in node.value:
        if not isinstance(key, yaml.ScalarNode) or key.value in result:
            raise ValueError("Неоднозначная конфигурация Mnemon.")
        result[key.value] = value
    return result


def configure(profile, raw):
    pkg = profile / "node_modules/dsh-mnemon/package.json"
    if not pkg.is_file():
        raise ValueError("Mnemon отсутствует в выбранном профиле.")
    meta = json.loads(pkg.read_text(encoding="utf8"))
    if (meta.get("name"), meta.get("version")) != ("dsh-mnemon", "0.5.52"):
        raise ValueError("Поддерживается установленный Mnemon 0.5.52.")
    text = raw.decode("utf8")
    tree = yaml.compose(text)
    items = tree.value if isinstance(tree, yaml.SequenceNode) else []
    configs = []
    for item in items:
        record = mapping(item)
        if getattr(record.get("id"), "value", None) == "mnemon":
            if getattr(record.get("name"), "value", None) != "dsh-mnemon" or "disabled" in record:
                raise ValueError("Неподдерживаемая декларация Mnemon.")
            first, last = item.start_mark.index, item.end_mark.index
            if any(isinstance(token, (yaml.AliasToken, yaml.AnchorToken)) and first <= token.start_mark.index < last for token in yaml.scan(text)):
                raise ValueError("Ссылки YAML в декларации Mnemon требуют ручной проверки.")
            configs.append(mapping(record.get("config")))
    if len(configs) != 1:
        raise ValueError("Нужна одна существующая декларация Mnemon в cordis.patch.yml.")
    c = configs[0]
    def group(key):
        return mapping(c.get(key))
    def field(fields, key):
        node = fields.get(key)
        if not isinstance(node, yaml.ScalarNode) or node.style not in (None, "'", '"'):
            raise ValueError(f"Неподдерживаемое поле Mnemon: {key}")
        return node
    if any(field(c,k).value != "guided" for k in ("recallMode","writebackMode")) or field(group("recallQuality"),"policy").value != "strict-v1":
        raise ValueError("Для этой настройки нужны guided и strict-v1.")
    model = group("taskAgentModel")
    idle = group("idleReview")
    edits = [(c,"idleReviewMs","120000"),(idle,"minIntervalMs","900000"),(idle,"maxPerSession","4"),
             (model,"mode","fixed"),(model,"provider","deepseek-official"),(model,"model","deepseek-flash")]
    spans = []
    for fields,key,value in edits:
        node = field(fields,key)
        segment = text[node.start_mark.index:node.end_mark.index]
        if segment.strip(chr(39) + chr(34)) != node.value:
            raise ValueError("Ссылки и сложные значения Mnemon требуют ручной проверки.")
        spans.append((node.start_mark.index,node.end_mark.index,value))
    for start,end,value in sorted(spans,reverse=True):
        text = text[:start]+value+text[end:]
    return text.encode("utf8")
