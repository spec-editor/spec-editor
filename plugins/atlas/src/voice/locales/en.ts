import type {VoiceLocale} from '../locale';

export default {
  id:'en',label:'English',default:true,
  numberWords:{zero:'0',oh:'0',one:'1',two:'2',three:'3',four:'4',five:'5',six:'6',seven:'7',eight:'8',nine:'9'},
  confirmations:['^(?:the )?(?:first|1)(?: one| option)?$','^(?:the )?(?:second|2)(?: one| option)?$','^(?:the )?(?:third|3)(?: one| option)?$','^(?:the )?(?:fourth|4)(?: one| option)?$'],
  spokenIds:[{utterance:'DSC zero zero seven',id:'DSC-007'},{utterance:'CA 30',id:'CA-030'}],
  examples:[
    {utterance:'go back',command:{kind:'back'}},{utterance:'close popup',command:{kind:'close'}},
    {utterance:'read the summary',command:{kind:'summary'}},{utterance:'stop speaking',command:{kind:'stop'}},
    {utterance:'show whole project',command:{kind:'scope',value:'project'}},{utterance:'return to the slice',command:{kind:'scope',value:'prepared'}},
    {utterance:'next trace hop',command:{kind:'hop',offset:1}},{utterance:'previous step',command:{kind:'hop',offset:-1}},
    {utterance:'show links',command:{kind:'links'}},{utterance:'open code for this',command:{kind:'code'}},
    {utterance:'load scenario demo',command:{kind:'demo',id:'scenario-investigation'}},{utterance:'clear lens',command:{kind:'lens',id:null}},
    {utterance:'show map',command:{kind:'representation',value:'map'}},{utterance:'show WIP',command:{kind:'representation',value:'work'}},
    {utterance:'show ER model',command:{kind:'aspect',id:'data_entities'}},{utterance:'open DSC zero zero seven',command:{kind:'element',id:'DSC-007'}},
  ],
  confirmationExamples:["first one", "second one", "third option", "the fourth"],
  commands:{
    back:[{pattern:'^(go )?back$'}],
    close:[{pattern:'^close( details| popup)?$'}],
    summary:[{pattern:'^(read( the)? summary|summari[sz]e( this)?|summary)$'}],
    stop:[{pattern:'^(stop( speaking)?|quiet)$'}],
    scope:[{pattern:'^(show |open )?(whole|entire) project$',value:'project'},{pattern:'^(apply|show|return to)( the)? slice$',value:'prepared'}],
    hop:[{pattern:'^next( trace)? (hop|step)$',offset:1},{pattern:'^previous( trace)? (hop|step)$',offset:-1}],
    links:[{pattern:'^(show |inspect )?(its |all |the )?(links|connections)$'}],
    code:[{pattern:'^(show|open)( the)? code( for (this|it))?$'}],
    demo:[{pattern:'^load (the )?scenario demo$',id:'scenario-investigation'},{pattern:'^load (the )?coverage demo$',id:'coverage-sample'}],
    lens:[{pattern:'^(clear|remove)( the)? lens$'},{pattern:'^use lens (.+)$',value:'capture'}],
    representation:Object.entries({map:'map',coverage:'coverage',traces:'traces',work:'work|wip|work in progress',priority:'priorities|priority tasks',gaps:'gaps'}).map(([value,names])=>({pattern:`^(?:(?:show|open)\\s+)?(?:(?:the|my)\\s+)?(?:${names})(?:\\s+(?:in (?:this|the) slice|view|board))?$`,value})),
    aspect:[{pattern:'^(show |open )?(the )?er model$',id:'data_entities'},{pattern:'^(?:(?:show|open|select|focus)\\s+)?(?:aspect\\s+)?(.+)$'}],
    element:[{pattern:'^(?:(?:show|open|select|focus)\\s+)?(.+)$'}],
  },
} satisfies VoiceLocale;
