# Korean Assist Agent for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg?style=for-the-badge)](https://github.com/hacs/integration)
![version](https://img.shields.io/badge/version-v1.0.5-blue.svg?style=for-the-badge)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-Support%20Me-F16061?style=for-the-badge&logo=ko-fi)](https://ko-fi.com/plplaaa2)

**Korean Assist Agent**는 한국어 음성 명령을 자동 교정하여 Home Assistant Local Assist Agent에 전달하고 기본 대화에서 지원 안 되는 기능을 추가한 대화 에이전트입니다.

## 주요 기능

- **복합 전원 명령** “컴퓨터 켜고 거실 등 끄고 서재 등 켜 줘”처럼 대상과 동작을 띄어 말한 명령을 순서대로 처리합니다. 각 명령에 기존 교정 설정을 적용하고 결과를 번호순으로 한 번에 읽어 줍니다. 일부 명령이 실패해도 다음 명령을 처리하므로, 다시 요청할 때는 실패한 명령만 말해 주세요.

- **한국어 음성 인식 교정** 기기·영역 이름과 동작 표현의 어미·띄어쓰기를 보정합니다. 예를 들어 “서제 등”으로 인식된 이름이 “서재 등”으로 확인되면 교정한 이름으로 요청합니다.
- **LLM 폴백** 로컬에서 처리하지 못한 요청을 선택한 LLM 에이전트에 전달할 수 있습니다.
- **Local Assist Tools 지원** LLM Agent만 사용하던 **Assist Tools**를 연동해 간단한 음성 명령을 로컬로 처리합니다. [로컬 Assist 도구 설정](USAGE.md#로컬-assist-tools-사용)

## 설치

Home Assistant Core 2026.11.0 이상이 필요합니다.

### 마켓 플레이스

HACS에 정식 등록된 후에는 HACS에서 **Korean Assist Agent**를 검색하여 설치할 수 있습니다.

정식 등록 전에는 아래 링크를 사용해 사용자 지정 저장소로 추가합니다.

[![마켓 플레이스에서 저장소 열기](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=plplaaa2&repository=korean_assist_agent&category=integration)

마켓 플레이스에서 이 저장소를 사용자 지정 통합 저장소로 추가하고 **Korean Assist Agent**를 설치한 뒤 Home Assistant를 재시작합니다.

### 수동 설치

`custom_components/korean_assist_agent` 폴더 전체를 Home Assistant의 `config/custom_components/`에 복사하고 재시작합니다.

## 설정

1. **설정 → 기기 및 서비스 → 통합 추가**를 엽니다.
2. **Korean Assist Agent**를 검색하여 추가합니다.
3. 통합의 **구성**에서 교정 기능, 유사도와 LLM 폴백을 설정합니다.
4. **설정 → 음성 도우미**에서 사용할 어시스턴트의 대화 에이전트로 Korean Assist Agent를 선택합니다.
5. 제어할 기기를 Assist에 노출합니다.

> [!IMPORTANT]
> 로컬 도구를 사용하려면 해당 제공자를 먼저 설치하고 설정해야 합니다.
>
> - 날씨·이력·알람·에어컨·예약 제어: [Assist Tools](https://github.com/plplaaa2/ha_assist_tools)
> - 라디오: [Korea Radio 통합](https://github.com/plplaaa2/korea_radio_hacs)과 [Korea Radio 애드온](https://github.com/plplaaa2/korea_radio_addon) 또는 호환 API 서버
>
> 설치한 제공자는 Korean Assist Agent의 **구성 → 로컬 Assist 도구**에서 선택합니다. 자세한 내용은 [사용 가이드](USAGE.md#로컬-assist-tools-사용)를 확인하세요.

**주의:** 기기 이름이 영역 이름과 겹치는 경우, 예를 들어 거실의 기기를 `거실 등`으로 설정한 경우에는 발화가 특정 기기가 아닌 영역 전체에 대한 명령으로 해석될 수 있습니다. 이때 해당 영역에 노출된 여러 조명이나 기기가 함께 켜지거나 꺼질 수 있으므로 이름과 음성 명령의 동작을 확인하세요.

## 사용 방법

### LLM의 Assist Tools로 연결하기

LLM에 기기 목록을 전달하는 대신, 한국어 명령을 Korean Assist Agent에 맡길 수 있습니다. 사용자 정의 Assist API 선택을 지원하는 LLM 통합이 필요합니다.

1. Korean Assist Agent를 설치·설정하고 제어할 기기를 Assist에 노출합니다. 날씨·알람 등 추가 기능을 사용하려면 위의 로컬 도구 제공자도 설정합니다.
2. 사용할 LLM 통합의 설정에서 **Assist Tools 또는 제어 API 선택 항목**을 엽니다. 항목 이름은 LLM 통합에 따라 다를 수 있습니다.
3. **`Korean Assist Agent: 설정 이름`**을 선택합니다. 기본 Assist 제어 API를 대신하는 구성이면 기존 기본 Assist API 선택을 해제합니다.
4. Korean Assist Agent의 **구성 → LLM 폴백**에서 해당 LLM 에이전트를 선택합니다. 음성 도우미의 대화 에이전트는 Korean Assist Agent로 유지하면 기본 명령은 로컬에서 처리하고, 처리하지 못한 요청만 LLM에 전달합니다.

LLM이 제어가 필요하다고 판단하면 `korean_assist_command` 도구로 “서재 등 꺼줘”, “거실 조명 상태 알려줘” 같은 짧은 한국어 구어체 명령을 전달합니다. 도구 호출은 선택한 Korean Assist Agent의 교정·로컬 도구 설정을 사용하며, 다시 LLM으로 폴백하지 않습니다. 처리에 필요한 정보가 부족하면 LLM이 사용자에게 확인한 뒤 완전한 명령으로 다시 요청합니다.

이 전용 API는 기기 목록을 프롬프트에 포함하지 않습니다. LLM 통합의 별도 설정이나 다른 API에서 기기 정보를 추가하면 해당 정보는 계속 전달될 수 있습니다. 대상은 Assist에 노출된 기기에서 찾으므로, 실제 기기·영역 이름을 포함해 말해 주세요.

LLM을 대화 에이전트로 직접 선택한 구성에서도 같은 도구를 사용할 수 있습니다. 이 경우 모든 요청을 LLM이 먼저 받습니다.

에이전트 옵션, 로컬 도구 설정과 음성 명령 예시, 이어 말하기 및 문제 해결 방법은 [사용 가이드](USAGE.md)에서 확인하세요.

## 지원

버전별 변경 사항은 [변경 내역](CHANGELOG.md)에서 확인할 수 있습니다.

문제는 [GitHub Issues](https://github.com/plplaaa2/korean_assist_agent/issues)에 Home Assistant 버전과 재현 방법을 포함해 알려주세요. 공유하는 로그에서 토큰과 개인 정보는 제거해 주세요.

[Ko-fi에서 프로젝트 후원하기](https://ko-fi.com/plplaaa2)
