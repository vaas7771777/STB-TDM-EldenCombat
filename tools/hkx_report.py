"""Make a local, searchable report from hkx_audit.py output. No network or game files needed."""
import argparse
from collections import Counter
import json
from pathlib import Path


def compact(data, comparison=None):
    secondary = {}
    if comparison:
        if any(data[key] != comparison[key] for key in ("profile", "inputs", "configs", "calibration")):
            raise ValueError("comparison inputs or calibration do not match")
        secondary = {p: [h["result"] for h in row["contacts"]] for row in comparison["rows"] for p in row["paths"]}
    seams = {j["short"]: j["seam"] for j in data["jumps"] if "seam" in j}
    items = []
    total = Counter(changed=0)
    for r in data["rows"]:
        paths = r["paths"]
        weight = len(paths)
        badge = set()
        if r["errors"]:
            badge.add("error")
        badge.update(r["warnings"])
        if r.get("drift") and r["drift"]["units"] >= 45:
            badge.add("foot")
        if r.get("rebound", [0])[0] >= 40:
            badge.add("bone")
        hits = []
        for i, h in enumerate(r["contacts"]):
            if h["result"] != "front":
                badge.add(h["result"])
            if abs(h["nearest_ms"] or 0.) > 65:
                badge.add("time")
            if h.get("same_hand_gap_ms", 9999) < 1:
                badge.add("close")
            unstable = comparison and secondary[paths[0]][i] != h["result"]
            if unstable:
                badge.add("unstable")
                total["changed"] += weight
            hits.append(dict(n=h["index"], side=h["side"], t=h["marker"], a=h["start"], b=h["end"],
                             label=h["result"], angle=h["angles"], reach=h["front"], gap=h["clearance"],
                             tall=h["tall_clearance"], nearest=h["nearest_ms"], tip=h["tip"],
                             pause=h.get("same_hand_gap_ms"), other=secondary[paths[0]][i] if unstable else "",
                             variants=h.get("variants", {})))
        total["files"] += weight
        total["markers"] += weight*r.get("markers", 0)
        total["windows"] += weight*r.get("windows", 0)
        total["frames"] += weight*r.get("frames", 0)
        items.append(dict(paths=paths, sha=r["sha256"], kind=r["kind"], labels=sorted(badge),
                          right=r.get("right"), left=r.get("left"), duration=r.get("duration", 0),
                          n=r.get("frames", 0), hits=hits, errors=r["errors"], foot=r.get("drift"),
                          bounce=r.get("rebound"), context=r.get("rebound_context"), combo=r.get("combo"),
                          root=r.get("displacement"), peak=r.get("peak_rotation"),
                          seams=[seams[p] for p in paths if p in seams]))
    rank = ["error", "landing_seam", "before_open", "after_close", "no_sector", "side_only", "out_of_order", "foot",
            "bone", "time", "edge", "combo_overlaps_collision", "close"]
    def key(r):
        first = min((rank.index(v) for v in r["labels"] if v in rank), default=len(rank))
        return (first, "BackhandBlade2H" in r["paths"][0], r["kind"] != "ground",
                -(r["foot"] or {}).get("units", 0), r["paths"][0])
    items.sort(key=key)
    return dict(items=items, total=dict(total), other=len(data["non_clips"]), profile=data["profile"],
                rate=data["rate"], control=(comparison or {}).get("rate"), diff=data["manifest_diff"],
                jumps=len(data["jumps"]), jumpErrors=[r for r in data["jumps"] if r["problems"]])


PAGE = r"""<!doctype html>
<html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>STB · Проверка анимаций Elden Combat</title>
<style>
*{box-sizing:border-box}body{margin:0;color:#e8eaf0;background:#131820;font:15px/1.48 'Segoe UI',sans-serif}
main{width:min(1330px,96%);margin:28px auto}h1{font-size:clamp(22px,3vw,34px);line-height:1.2;margin:8px 0}
h2{font-size:19px}b,strong{font-weight:600}small,.sub{color:#afbdce;font-size:13px}.label{letter-spacing:2px;color:#7adace}
a,summary{color:#84d8ca;cursor:pointer}details{margin:10px 0}article,section{background:#1c2330;border:1px solid #354050;
border-radius:8px;margin:12px 0;padding:16px}article{display:flex;flex-wrap:wrap;gap:12px 35px}article strong{display:block;
font-size:25px}input,select,button{padding:9px 10px;background:#17202c;color:#fff;border:1px solid #435165;border-radius:5px;
font:inherit}input{flex:1;min-width:170px}button:hover{border-color:#84d8ca}button{cursor:pointer}button:disabled{opacity:.35}
nav{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:15px 0}table{border-collapse:collapse;width:100%}td,th{
padding:10px 9px;border-bottom:1px solid #343e4c;vertical-align:top;text-align:left}th{font-weight:500;color:#afbdce}
tbody tr:hover{background:#1f2936}.tag{display:inline-block;margin:2px 3px 2px 0;border-radius:4px;padding:2px 6px;
font-size:12px;color:#eed59a;background:#453922}.bad{background:#502f36;color:#ffb4ad}.ok{background:#1b3d3a;color:#83dfbe}
pre,code{font:13px/1.5 Consolas,monospace;white-space:pre-wrap;overflow-wrap:anywhere}pre{margin:7px 0}.scroll{overflow:auto}
summary{font-weight:600}#count{margin-left:auto}.data{min-width:780px}.data td:first-child{width:45%}.data td:nth-child(2){width:14%}
.line{display:flex;position:relative;height:9px;background:#354353;border-radius:3px;margin:6px 0 2px;min-width:100px}
.line i{background:#4b9d92;position:absolute;top:0;bottom:0}.line em{background:white;position:absolute;top:-2px;bottom:-2px;width:2px}
.more{padding:12px 18px;background:#19212d}p{margin:7px 0}li{margin:5px 0}
</style>
<main><div class="label">STB &nbsp; / &nbsp; ELDEN COMBAT</div><h1>Проверка анимаций HKX</h1>
<div id="meta" class="sub"></div><article id="metrics"></article><div id="status"></div>
<details><summary>Как читать результаты</summary><section>
<p>Выбери фильтр, затем раскрой строку. Белая риска показывает HitFrame, зелёная полоса — интервал Collision_Add → Collision_Remove той же руки. Время дано в миллисекундах самого клипа. Несколько путей в одной строке означают одинаковые байты при одном профиле оружия.</p>
<ul><li>Проверка геометрии использует неподвижную вертикальную капсулу на расстоянии 55–205 игровых единиц от положения героя в момент метки. Лучи направлены прямо и под углами ±15° и ±30°. Ось капсулы лежит на высоте 34–112, основной суммарный радиус равен 22. Для высокой цели верх поднят до 140.</li>
<li>Досягаемость — самая дальняя точка на центральном луче за время окна. Зазор больше нуля означает, что клинок не достиг стандартной цели прямо впереди. Отрицательный зазор показывает глубину пересечения. Результат зависит от оружия, движения, роста, дистанции и настроек Precision.</li>
<li>Пограничный контакт исчезает при уменьшении радиуса до 17. Сдвиг более 65 мс относится к ближайшему движущемуся пересечению на центральном луче. Минус означает, что пересечение раньше метки. Разрыв окон менее 1 мс сам по себе допустим.</li>
<li>Стопа отмечена при общем смещении стопы и носка на 45 единиц или больше у пола примерно за 0,14–0,16 с до отмены или следующего удара. Резкий поворот — локальный скачок кости на 40° или больше с быстрым возвратом. Это кандидаты на визуальную проверку.</li>
<li>На стыке прыжка сравниваются последний кадр полёта и первый кадр короткого приземления. Отмечены расхождения более 1° или 0,5 ед. в локальных координатах кости, а также разное число треков. Расстояния между кистями в двух позах и смещение оружия рассчитаны относительно героя. Игра может начать переход раньше и смешать позы.</li>
<li>Игровые попадания здесь не измерялись. Полёт и полное приземление — варианты одной атаки. Для прыжков высота персонажа относительно мира неизвестна. Для кулаков проверяется кисть. Позиция тестовой капсулы не воспроизводит смещения хитбоксов Precision.</li></ul></section></details>
<nav><input id="q" placeholder="Поиск по пути, оружию или SHA-256" aria-label="Поиск"><select id="type" aria-label="Тип"></select>
<select id="issue" aria-label="Замечание"></select><button id="reset">Сбросить</button></nav>
<nav><button id="prev">←</button><span id="page"></span><button id="next">→</button><span id="count"></span></nav>
<div class="scroll"><table class="data"><thead><tr><th>Набор и клип · раскрыть</th><th>Длина</th><th>Контакты</th><th>Проверить</th></tr></thead><tbody id="grid"></tbody></table></div>
<noscript>Для поиска и таблицы включи JavaScript. Исходные данные находятся в audit.json.</noscript></main>
<script id="data" type="application/json">__DATA__</script>
<script>
const d=JSON.parse(document.getElementById('data').textContent), $=id=>document.getElementById(id);
const e=v=>String(v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const fmt=(n,d=1)=>n==null?'—':n.toLocaleString('ru-RU',{maximumFractionDigits:d}), ms=n=>fmt(n*1000,1);
const names={ground:'Наземные атаки',air:'В воздухе',landing:'Приземления',short:'Короткие приземления',
intro:'Входы в атаку',dodge:'Увороты',attachment:'Крепления',locomotion:'Движение и стойка',invalid:'Не прочитано'};
const tags={error:'Ошибка данных',landing_seam:'Стык прыжка',no_sector:'Вне пяти лучей',before_open:'До открытия',after_close:'После закрытия',
side_only:'Только сбоку',edge:'Граница радиуса',foot:'Смещение стопы',bone:'Поворот и возврат',time:'Сдвиг >65 мс',
out_of_order:'Порядок событий',combo_overlaps_collision:'Комбо до закрытия',unstable:'Зависит от частоты',close:'Пауза <1 мс',front:'Спереди'};
const badge=k=>'<span class="tag '+(['no_sector','error','before_open','after_close'].includes(k)?'bad':k=='front'?'ok':'')+'">'+e(tags[k]||k)+'</span>';
const total=rows=>rows.reduce((n,r)=>n+r.paths.length,0);
$('metrics').innerHTML=Object.entries({'Файлы анимаций':d.total.files,'Кадры по путям':d.total.frames,'Метки попадания':d.total.markers,
'Окна коллизии':d.total.windows,'Тройки прыжков':d.jumps,'Служебные HKX':d.other}).map(([k,v])=>'<div><strong>'+fmt(v)+'</strong><small>'+k+'</small></div>').join('');
$('meta').textContent='Профиль '+d.profile+' · '+d.rate+' Гц'+(d.control?' · Проверка на '+d.control+' Гц · Расхождения у '+fmt(d.total.changed)+' из '+fmt(d.total.markers)+' контактов':'')+' · Статический анализ';
$('status').textContent='Файлов с ошибками структуры или временной шкалы — '+total(d.items.filter(r=>r.errors.length))+
'. Ошибок разметки прыжков — '+d.jumpErrors.length+'. Стыков с расхождением поз — '+total(d.items.filter(r=>r.labels.includes('landing_seam')))+'. Расхождений с манифестом — '+d.diff.length+'.';
function options(id,dict,label,test){$(id).add(new Option(label,''));for(const [k,v] of Object.entries(dict)){
const n=total(d.items.filter(r=>test(r,k)));if(n)$(id).add(new Option(v+' · '+n,k))}}
options('type',names,'Все типы',(r,k)=>r.kind===k);
options('issue',{flag:'Все замечания',...tags},'Все результаты',(r,k)=>k=='flag'?r.labels.length:k!='front'&&r.labels.includes(k));
function extra(r){
 const a=r.foot,b=r.bounce;let s='<p>'+e(names[r.kind])+' · '+r.n+' кадров</p>';
 if(r.errors.length)s+='<p>'+e(r.errors.join(', '))+'</p>';
 if(r.combo?.length)s+='<p>Комбо открывается в '+ms(Math.min(...r.combo))+' мс.</p>';
 if(r.root)s+='<p>Смещение по аннотациям X, Y, Z &nbsp; '+r.root.map(x=>fmt(x)).join(' / ')+'</p>';
 if(a)s+='<p>Смещение у пола · '+(a.side=='L'?'левая':'правая')+' стопа · '+fmt(a.units)+' ед. за '+ms(a.start)+'–'+ms(a.end)+' мс.</p>';
 if(b?.[0]>=20)s+='<p>Локальный поворот и возврат · '+e(b[1])+' · '+fmt(b[0])+'° в '+ms(b[2])+' мс. Разница до и после '+fmt(b[3])+'°.</p>';
 if(r.context)s+='<p>'+e(r.context.bone)+' · отклонение от середины пути '+fmt(r.context.midpoint_deviation)+' ед. Путь за два кадра '+fmt(r.context.path)+' ед., по прямой '+fmt(r.context.net)+' ед.</p>';
 function offsets(v){return 'левая кисть '+fmt(v.left)+' · правая кисть '+fmt(v.right)+' · голова '+fmt(v.head)+(v.tip==null?'':' · конец оружия '+fmt(v.tip))}
 for(const x of r.seams)s+='<p>Полёт → короткое приземление · '+x.tracks.join(' / ')+' треков. Максимальный поворот '+fmt(x.angle)+'° · '+e(x.bone)+'. Максимальное смещение в суставе '+fmt(x.translation)+' ед.</p>'+
 '<p>По конечной позе, ед. · '+offsets(x.end)+'</p><p>При раннем переходе в '+ms(x.earliest)+' мс, ед. · '+offsets(x.early)+'</p>';
 for(const h of r.hits){s+='<section><b>№ '+h.n+' · '+(h.side==='L'?'левая':'правая')+' · '+e(h.side==='L'?r.left:r.right)+'</b> '+badge(h.label)+
 (h.other?' &nbsp; Контроль '+badge(h.other):'')+'<div class="line"><i style="left:'+100*h.a/r.duration+'%;width:'+100*(h.b-h.a)/r.duration+'%"></i><em style="left:'+100*h.t/r.duration+'%"></em></div>'+
 '<p>Окно '+ms(h.a)+'–'+ms(h.b)+' мс · метка '+ms(h.t)+' мс · сдвиг '+fmt(h.nearest)+' мс</p>'+
 (h.pause==null?'':'<p>Пауза после предыдущего окна этой руки '+fmt(h.pause,3)+' мс.</p>')+
 '<p>Досягаемость '+(h.reach?fmt(h.reach):'—')+' · зазор '+fmt(h.gap)+' · высокая цель '+fmt(h.tall)+' · углы '+(h.angle.length?h.angle.join('°, ')+'°':'—')+'</p>'+
 '<small>Конец оружия или кисть в момент метки · X, Y, Z &nbsp; '+h.tip.map(x=>fmt(x)).join(' / ')+'</small>';
 if(Object.keys(h.variants).length)s+='<details><summary>Варианты экипировки</summary>'+Object.entries(h.variants).map(([m,v])=>'<div>'+e(m)+' '+badge(v[0])+' · зазор '+fmt(v[3])+'</div>').join('')+'</details>';
 s+='</section>'}
 return s+'<pre>'+e(r.sha)+'\n'+e(r.paths.join('\n'))+'</pre>';
}
let page=0, size=35;
function render(){
 const q=$('q').value.trim().toLowerCase(), type=$('type').value, issue=$('issue').value;
 const found=d.items.filter(r=>(!type||r.kind===type)&&(!issue||(issue==='flag'?r.labels.length:r.labels.includes(issue)))&&
 (!q||[r.right,r.left,r.sha,...r.paths,...r.hits.flatMap(h=>Object.keys(h.variants))].join(' ').toLowerCase().includes(q)));
 const pages=Math.max(1,Math.ceil(found.length/size));page=Math.min(pages-1,Math.max(0,page));
 $('page').textContent=(page+1)+' / '+pages;$('prev').disabled=!page;$('next').disabled=page===pages-1;
 $('count').textContent='Файлов '+fmt(total(found))+' · Строк '+fmt(found.length);
 $('grid').innerHTML=found.slice(page*size,(page+1)*size).map((r,i)=>{
 const f=r.paths[0].replace('OpenAnimationReplacer/STB Elden Combat/','').replace('OpenAnimationReplacer/STB Universal Retarget - Dual Daggers/','Dual / ').replace('OpenAnimationReplacer/STB Khazan Forward Dodge/','Khazan / ');
 return '<tr><td><details><summary>'+e(f)+(r.paths.length>1?' ×'+r.paths.length:'')+'</summary><div class="more" id="detail'+i+'"></div></details><small>'+
 e(names[r.kind])+'</small></td><td>'+ms(r.duration)+' мс</td><td>'+r.hits.map(h=>h.side).join(' → ')+'</td><td>'+r.labels.map(badge).join(' ')+'</td></tr>'}).join('');
 $('grid').querySelectorAll('details').forEach((el,i)=>el.ontoggle=()=>{if(el.open&&el.isConnected)el.querySelector('.more').innerHTML=extra(found[page*size+i])});
}
for(const k of ['q','type','issue'])$(k).oninput=()=>{page=0;render()};
$('prev').onclick=()=>{page--;render()};$('next').onclick=()=>{page++;render()};
$('reset').onclick=()=>{for(const k of ['q','type','issue'])$(k).value='';page=0;render()};render();
</script></html>"""


def render(data, compare=None):
    payload = json.dumps(compact(data, compare), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return PAGE.replace("__DATA__", payload.replace("<", r"\u003c"))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("audit", type=Path)
    cli.add_argument("--compare", type=Path)
    args = cli.parse_args()
    def read(path):
        return json.loads(path.read_text(encoding="utf-8"))
    html = render(read(args.audit), read(args.compare) if args.compare else None)
    destination = args.audit.with_name("report.html")
    with destination.open("x", encoding="utf-8") as file:
        file.write(html)
    print(destination)
