import type {VoiceLocale} from '../locale';

export default {
  id:'ru',label:'Русский',
  numberWords:{ноль:'0',один:'1',два:'2',три:'3',четыре:'4',пять:'5',шесть:'6',семь:'7',восемь:'8',девять:'9'},
  confirmations:['^(?:первый|первая|первое|1)(?: вариант)?$','^(?:второй|вторая|второе|2)(?: вариант)?$','^(?:третий|третья|третье|3)(?: вариант)?$','^(?:четвертый|четвёртый|четвертая|четвёртая|четвертое|четвёртое|4)(?: вариант)?$'],
  spokenIds:[{utterance:'DSC ноль ноль семь',id:'DSC-007'},{utterance:'CA три ноль',id:'CA-030'}],
  examples:[
    ...['назад'].map(utterance=>({utterance,command:{kind:'back' as const}})),
    ...['закрыть'].map(utterance=>({utterance,command:{kind:'close' as const}})),
    ...['прочитай','прочитай резюме','резюме'].map(utterance=>({utterance,command:{kind:'summary' as const}})),
    {utterance:'стоп',command:{kind:'stop'}},
    {utterance:'весь проект',command:{kind:'scope',value:'project'}},{utterance:'текущий срез',command:{kind:'scope',value:'prepared'}},
    {utterance:'следующий шаг',command:{kind:'hop',offset:1}},{utterance:'предыдущий шаг',command:{kind:'hop',offset:-1}},
    {utterance:'покажи связи',command:{kind:'links'}},{utterance:'покажи код',command:{kind:'code'}},
    {utterance:'загрузи демо сценария',command:{kind:'demo',id:'scenario-investigation'}},{utterance:'убери линзу',command:{kind:'lens',id:null}},
    ...Object.entries({карта:'map',покрытие:'coverage',трассировки:'traces',приоритеты:'priority',пробелы:'gaps'} as const).flatMap(([name,value])=>[name,`покажи ${name}`].map(utterance=>({utterance,command:{kind:'representation' as const,value}}))),
    {utterance:'покажи модель данных',command:{kind:'aspect',id:'data_entities'}},
    ...['покажи','открой','выбери'].map(verb=>({utterance:`${verb} DSC ноль ноль семь`,command:{kind:'element' as const,id:'DSC-007'}})),
  ],
  confirmationExamples:["первый вариант", "второй", "третье", "четвёртая"],
  commands:{
    back:[{pattern:'^назад$'}],close:[{pattern:'^закрыть$'}],
    summary:[{pattern:'^(прочитай( резюме)?|резюме)$'}],stop:[{pattern:'^стоп$'}],
    scope:[{pattern:'^весь проект$',value:'project'},{pattern:'^текущий срез$',value:'prepared'}],
    hop:[{pattern:'^следующий шаг$',offset:1},{pattern:'^предыдущий шаг$',offset:-1}],
    links:[{pattern:'^покажи связи$'}],code:[{pattern:'^покажи код$'}],
    demo:[{pattern:'^загрузи демо сценария$',id:'scenario-investigation'},{pattern:'^загрузи демо покрытия$',id:'coverage-sample'}],
    lens:[{pattern:'^(убери|сними) линзу$'},{pattern:'^используй линзу (.+)$',value:'capture'}],
    representation:Object.entries({map:'карта',coverage:'покрытие',traces:'трассировки',work:'работа|в работе',priority:'приоритеты',gaps:'пробелы'}).map(([value,names])=>({pattern:`^(?:покажи\\s+)?(?:${names})$`,value})),
    aspect:[{pattern:'^покажи модель данных$',id:'data_entities'},{pattern:'^(?:(?:покажи|открой|выбери)\\s+)?(?:аспект\\s+)?(.+)$'}],
    element:[{pattern:'^(?:(?:покажи|открой|выбери)\\s+)?(.+)$'}],
  },
} satisfies VoiceLocale;
