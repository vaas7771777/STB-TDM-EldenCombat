# TDM Modified и Elden Combat

Два мода для Skyrim SE 1.5.97 и сборки STB 3.2.12. Снимок от 25 декабря 2026 года. Готовые файлы взяты из профиля MO2 после объединения исправлений.

| Мод | Готовая папка для MO2 | Исходники DLL |
| --- | --- | --- |
| TDM Modified | [mods/TDM Modified](mods/TDM%20Modified) | [src/TDM](src/TDM) |
| Elden Combat | [mods/Elden Combat](mods/Elden%20Combat) | [src/EldenCombat](src/EldenCombat) |

## Установка в STB

1. Закрой игру и MO2. Скопируй нужные папки из `mods` в каталог модов MO2. У каждой папки должен быть собственный каталог `SKSE` непосредственно внутри неё.
2. Оставь включённым базовый **True Directional Movement**. Для модифицированного движения включи **TDM Modified** с приоритетом выше базового TDM и настроек STB. В комплекте лежат переводы, MCM и профиль поворотов Khazan.
3. Для боя Elden включи **Elden Combat** с приоритетом выше Nemesis Output. В нём уже есть DLC, графы от первого и третьего лица, оружейные анимации и скрипты. Выключи старые отдельные патчи и **Better PowerAttack Control**. Проверь активность `STB_EldenCombat.esp`, `STB_EldenDLC.esp` и `Maxsu_PowerAttackControl.esp`. Последний входит в комплект и нужен как мастер.
4. Для возврата к штатному бою отключи весь **Elden Combat** и верни **Better PowerAttack Control**. TDM Modified можно оставить.

**Общее ядро.** В обоих локальных профилях оставь включённым `STB 3.2.12 - Modified` (раньше `STB 452 - Test Core`). Оно содержит STB.dll с [изменениями #452](https://github.com/STB-Team/STB/pull/452), исправлениями спринта и DetectLife. Версия ядра — коммит `05d2a7e` на базе `5e1d232`. При запуске DLL сама определяет, доступны ли функции каждого мода. Отдельная версия STB.dll для No Elden не требуется.

| Профиль | TDM Modified | Elden Combat | Better PowerAttack Control |
|---|---|---|---|
| STB | Вкл. | Вкл. | Выкл. |
| STB - No Elden Combat | Выкл. | Выкл. | Вкл. |

Базовый True Directional Movement включён в обоих профилях. Ядро, базовый TDM, отдельные анимации Khazan и сама сборка STB в этот репозиторий не входят.

Со штатным TDM Elden Combat поддерживает режим **Vanilla Style** с оружием в руках. При смене режима перезапусти игру. В режиме Directional со штатным TDM обработчики EC отключаются, но анимации остаются активными. Для Directional используй TDM Modified.

## Сборка DLL

Нужны Git, Visual Studio 2026 с инструментами C++ и Windows SDK, CMake и vcpkg. Укажи каталог vcpkg в `VCPKG_ROOT`. Для установки готовых модов компиляция не требуется.

```powershell
git clone https://github.com/vaas7771777/STB-TDM-EldenCombat.git
Set-Location STB-TDM-EldenCombat
git submodule update --init
./build.ps1
```

[Скрипт сборки](build.ps1) использует отдельные каталоги CMake для двух вариантов CommonLibSSE. Для одной цели укажи `-Project TDM` или `-Project EldenCombat`. Результаты остаются в `build`. Скрипт не меняет установку игры или содержимое `mods`.

- `build/TDM/src/Release/TrueDirectionalMovement.dll`
- `build/EldenCombat/Release/STB_EldenCombat.dll`

TDM основан на [True Directional Movement](https://github.com/ersh1/TrueDirectionalMovement) с локальными изменениями STB. [Лицензия MIT и авторство Ersh](src/TDM/LICENSE) сохранены. Для Elden Combat выделена цель `STB_EldenCombat` из проекта TSW Combat. Ревизии зависимостей закреплены в Git.

## Проверка снимка

`python verify.py` проверяет SHA-256 всех файлов в `mods` по [SHA256SUMS](SHA256SUMS). Манифест относится к установленным версиям DLL. После новой компиляции двоичные файлы могут отличаться. Отладочные PDB, служебные файлы MO2 и локальные отчёты переноса анимаций исключены.
