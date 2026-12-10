# Korean Assist Agent for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg?style=for-the-badge)](https://github.com/hacs/integration)
![version](https://img.shields.io/badge/version-v1.0.0-blue.svg?style=for-the-badge)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-Support%20Me-F16061?style=for-the-badge&logo=ko-fi)](https://ko-fi.com/plplaaa2)

**Korean Assist Agent**는 한국어 음성 명령을 자동 교정하여 Home Assistant Local Assist Agent에 전달하고 기본 대화에서 지원 안 되는 기능을 추가한 대화 에이전트입니다.

## 주요 기능

- **한국어 음성 인식 교정** 기기·영역 이름과 동작 표현의 어미·띄어쓰기를 보정합니다. 예를 들어 “서제 등”으로 인식된 이름이 “서재 등”으로 확인되면 교정한 이름으로 요청합니다.
- **LLM 폴백** 로컬에서 처리하지 못한 요청을 선택한 LLM 에이전트에 전달할 수 있습니다.

- **Local Assist Tools 지원** LLM Agent만 사용하던 **Assist Tools**를 연동해 간단한 음성 명령을 로컬로 처리합니다. [로컬 Assist 도구 설정](#로컬-assist-tools-사용)

## 설치

### 마켓 플레이스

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

**주의:** 기기 이름이 영역 이름과 겹치는 경우, 예를 들어 거실의 기기를 `거실 등`으로 설정한 경우에는 발화가 특정 기기가 아닌 영역 전체에 대한 명령으로 해석될 수 있습니다. 이때 해당 영역에 노출된 여러 조명이나 기기가 함께 켜지거나 꺼질 수 있으므로 이름과 음성 명령의 동작을 확인하세요.

## 에이전트 옵션

**설정 → 기기 및 서비스 → Korean Assist Agent → 구성**에서 변경합니다.

교정 옵션은 **교정 세부 설정**에, 날씨 조회 선택은 **LLM 우선 조회 설정**에 묶여 있습니다.

| 항목 | 사용법 | 기본값 |
| --- | --- | --- |
| STT 자동 교정 | 교정 기능을 사용하려면 켭니다. 아래의 개별 교정 설정도 함께 확인합니다. | 끔 |
| 동작 교정 | STT 자동 교정과 함께 켜면 동작·질문 표현의 문장 끝 어미와 띄어쓰기를 교정합니다. | 켬 |
| 영역 이름 교정 | 미해결 영역 이름을 교정합니다. STT 자동 교정이 켜져 있고 HA 미리보기에서 대상이 확인되면 첫 요청에 사용합니다. | 켬 |
| 기기 이름 교정 | 노출된 기기 또는 장면의 이름과 이름 내부의 띄어쓰기를 교정합니다. STT 자동 교정도 켜야 합니다. | 켬 |
| 영역 이름 최소 유사도 | 영역 이름 비교에 사용할 최소 점수입니다. | 75% |
| 기기 이름 최소 유사도 | 기기 또는 장면 이름 비교에 사용할 최소 점수입니다. | 75% |
| LLM 폴백 에이전트 | 로컬 처리가 실패했을 때 요청을 전달할 대화 에이전트를 선택합니다. 끄려면 **사용 안 함**을 선택합니다. | 사용 안 함 |
| LLM 우선 사용 | 선택한 조회 항목을 로컬보다 LLM에 먼저 보내려면 켭니다. LLM 폴백 에이전트도 선택해야 합니다. | 끔 |
| LLM 우선 조회 항목 | LLM에 먼저 보낼 조회를 선택합니다. 현재 **날씨 조회**를 선택할 수 있습니다. | 선택 없음 |
| 로컬 Assist 도구 | 로컬에서 사용할 **Assist Alarm**, **Assist Climate**, **Assist Scheduled Control** 제공자를 선택합니다. | 선택 없음 |
| 상세 디버그 | Assist 디버그에 처리 단계와 결과를 상세하게 표시합니다. | 끔 |

유사도는 50~95% 범위에서 5% 단위로 선택합니다. 값이 높을수록 더 비슷한 이름을 요구합니다. 기존 설정이 있는 경우 저장된 값이 기본값보다 우선합니다.

유사도는 한글을 자모로 나누어 계산하므로 이름의 길이와 다른 자모 수에 따라 달라집니다. 예를 들어 `서제`와 `서재`는 75%이지만, `서제 등`과 `서재 등`은 같은 차이에도 85%입니다. 짧은 이름은 글자 하나에서 자모 여러 개가 달라지면 점수가 크게 낮아질 수 있습니다. 기준을 낮추면 다른 이름도 후보가 될 수 있으므로 상세 디버그에서 후보 점수를 함께 확인하세요.

첫 로컬 요청에 앞서 켜져 있는 항목의 교정만 적용합니다. 발화에 영역이 없으면 기기명과 동작 표현만 교정 대상이 됩니다. 영역명과 기기명이 모두 미해결이면 후보 영역에서 기기 이름을 비교합니다. 로봇청소기 구역 청소는 청소할 구역과 청소기 이름을 각각 확인합니다. 교정 결과를 합친 문장이 HA 미리보기에서 같은 인텐트와 슬롯을 유지하고 대상을 확인하면 첫 요청에 사용합니다. 미리보기에서 확인할 수 없으면 원문으로 요청합니다.

### 로컬 Assist Tools 사용

현재 지원 되는 Assist Tools는 아래의 HA Assist Tools 뿐입니다.

> [!IMPORTANT]
> 로컬 도구를 사용하려면 Home Assistant의 마켓플레이스의 **Assist Tools** 통합을 먼저 설치하세요. 설치 방법과 제공자별 설정은 저장소 에서 확인할 수 있습니다. [Assist Tools 저장소](https://github.com/plplaaa2/ha_assist_tools)

| 제공자 | 사용 방법 | 음성 명령 예시 |
| --- | --- | --- |
| **Assist Alarm** | Assist 기기에 연결된 스피커를 설정한 뒤 알람을 설정·조회하거나 울림을 멈춥니다. 1~12시에는 오전·오후를 함께 말하세요. | “내일 오전 7시에 알람 맞춰줘”, “울리는 알람 꺼줘” |
| **Assist Climate** | Assist에 노출된 에어컨의 냉방·난방·제습·송풍 모드를 변경하거나 지원 여부를 확인합니다. | “거실 에어컨 냉방”, “거실 에어컨 제습 모드 있어?” |
| **Assist Scheduled Control** | 기기 한 대의 전원이나 커버 동작을 일회성으로 예약하고, 대기 중인 예약을 조회·변경·취소합니다. | “10분 뒤에 거실 조명 꺼줘”, “기기 예약 뭐 있어?” |


### LLM 옵션 사용

LLM 폴백을 사용하려면 **LLM 폴백 에이전트**에서 설치된 대화 에이전트를 선택합니다. 로컬 처리와 재시도가 실패하면 원문을 한 번 전달합니다. 일부 대상이 이미 성공한 응답은 중복 제어를 막기 위해 전달하지 않습니다.

날씨 조회에 LLM을 먼저 사용하려면 **LLM 우선 사용**을 켜고 **LLM 우선 조회 항목**에서 **날씨 조회**를 선택합니다. Assist 파이프라인의 **명령을 로컬에서 우선 처리**는 꺼야 이 에이전트가 요청을 먼저 받을 수 있습니다. LLM 호출이 실패하거나 응답이 비어 있으면 기본 로컬 에이전트로 한 번 전달합니다.

### Home Assistant 기본 Assist의 한국어 지원 범위

2026년 12월 10일 기준 Home Assistant Core 2026.12.1과 해당 버전에 포함된 `home-assistant-intents` 2026.12.1의 공식 문장 정의를 확인했습니다. 아래 예시는 한국어 문장이 없거나 일부 슬롯 조합이 빠진 기능입니다. 실제 동작에는 기기 기능과 Assist 노출 설정도 영향을 줍니다.

| 기능 | Intent ID | 명령 예시 | 한국어 문장 제한 |
| --- | --- | --- | --- |
| 공조기 팬 모드 설정 | `HassClimateSetFanMode` | “거실 에어컨 팬 모드를 자동으로 설정해 줘” | 팬 모드 지정 문장이 없습니다. |
| 미디어 검색 후 재생 | `HassMediaSearchAndPlay` | “거실 스피커에서 아리랑 검색해서 틀어 줘” | 검색어를 지정하는 문장이 없습니다. |
| 볼륨 상대 조절 | `HassSetVolumeRelative` | “거실 스피커 볼륨을 10퍼센트만큼 올려 줘” | 볼륨 증감 방향이나 증감량을 지정하는 문장이 없습니다. |
| 영역 조명 색온도 설정 | `HassLightSet` | “침실 조명 전체 색온도를 2700켈빈으로 맞춰 줘” | 기기 이름과 색온도 조합은 지원하며, 영역과 색온도 조합은 빠져 있습니다. |
| 청소기를 지정해 구역 청소 | `HassVacuumCleanArea` | “로버로 주방 청소해 줘” | 현재 영역 청소 문장은 지원하며, 청소기 이름과 청소 구역을 함께 지정하는 조합은 빠져 있습니다. |

이 통합은 Home Assistant의 공식 한국어 Intent 문장을 우선 사용합니다. 공식 지원 현황과 문장 추가 기여 방법은 [한국어 Intent 지원 현황](https://ohf-voice.github.io/intents/language_ko.html)과 [공식 기여 안내](https://developers.home-assistant.io/docs/voice/intent-recognition/)에서 확인할 수 있습니다. 위 목록은 Home Assistant 버전에 따라 달라질 수 있습니다.

### 상세 디버그 사용

**상세 디버그**를 켜면 Assist 실행 기록의 `intent_output.response.speech.plain.extra_data.korean_assist_agent.steps`에서 처리 단계를 확인할 수 있습니다. 발화와 기기 이름 등이 포함될 수 있으므로 기록을 공유할 때 개인 정보를 확인하세요.

유사도 기준을 조정하려면 다음 순서로 확인합니다.

1. 에이전트 구성에서 **상세 디버그**를 켜고 음성 명령을 다시 실행합니다.
2. 해당 Assist 실행 기록에서 `steps`의 `similarity` 항목을 찾습니다. `top_candidates`에는 이름과 점수가 표시되고, `threshold`에는 적용된 기준이 표시됩니다.
3. 의도한 이름의 점수와 다른 후보들의 점수를 비교합니다. 의도한 이름이 기준에 미달하면 해당 영역 또는 기기 이름의 최소 유사도를 낮춰 다시 확인합니다. 다른 후보도 비슷한 점수라면 잘못 선택될 수 있으므로 기준을 신중하게 조정합니다.
4. 설정을 저장한 뒤 같은 명령으로 다시 확인합니다. 점수가 기준을 넘더라도 후보의 유일성과 인텐트 미리보기 결과에 따라 적용되지 않을 수 있습니다.

## 지원

버전별 변경 사항은 [변경 내역](CHANGELOG.md)에서 확인할 수 있습니다.

문제는 [GitHub Issues](https://github.com/plplaaa2/korean_assist_agent/issues)에 Home Assistant 버전과 재현 방법을 포함해 알려주세요. 공유하는 로그에서 토큰과 개인 정보는 제거해 주세요.

[Ko-fi에서 프로젝트 후원하기](https://ko-fi.com/plplaaa2)
