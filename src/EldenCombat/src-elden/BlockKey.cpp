#include "Modules.h"

namespace Modules
{
	void SetBlockKey(int a_key, bool a_keepMouse)
	{
		const auto map = RE::ControlMap::GetSingleton();
		const auto context = map ? map->controlMap[RE::UserEvents::INPUT_CONTEXT_ID::kGameplay] : nullptr;
		if (!context) {
			REX::ERROR("раскладка: нет ControlMap, блок не перенесен");
			return;
		}
		const std::string_view block = "Left Attack/Block";
		bool                   keyboardSet = false;
		for (auto& mapping : context->deviceMappings[RE::INPUT_DEVICE::kKeyboard]) {
			if (mapping.eventID == block) {
				REX::INFO("раскладка: блок на клавиатуре {:#x} -> {:#x}", mapping.inputKey, a_key);
				mapping.inputKey = static_cast<std::uint16_t>(a_key);
				keyboardSet = true;
			} else if (mapping.inputKey == a_key) {
				REX::WARN("раскладка: клавиша {:#x} занята еще и действием «{}»", a_key, mapping.eventID.c_str());
			}
		}
		for (auto& mapping : context->deviceMappings[RE::INPUT_DEVICE::kMouse]) {
			if (mapping.eventID == block && mapping.inputKey != 0xFF) {
				if (a_keepMouse) {
					REX::INFO("раскладка: «{}» на кнопке мыши {} остается (ее событие разбирает TSW)", block, mapping.inputKey);
				} else {
					REX::INFO("раскладка: блок с кнопки мыши {} снят", mapping.inputKey);
					mapping.inputKey = 0xFF;
				}
			}
		}
		if (!keyboardSet) {
			REX::ERROR("раскладка: в игровом контексте нет «{}» для клавиатуры", block);
		}
		// Движок ищет событие по нажатой клавише двоичным поиском (67242 +0x1D0, сравнение 0xC13510: inputKey, затем modifier),
		// поэтому массив после правки снова сортируется по тому же ключу. Без этого новая клавиша не находится.
		for (const auto device : { RE::INPUT_DEVICE::kKeyboard, RE::INPUT_DEVICE::kMouse }) {
			auto& mappings = context->deviceMappings[device];
			std::stable_sort(mappings.begin(), mappings.end(), [](const auto& a_lhs, const auto& a_rhs) {
				return a_lhs.inputKey != a_rhs.inputKey ? a_lhs.inputKey < a_rhs.inputKey : a_lhs.modifier < a_rhs.modifier;
			});
		}
	}

}
