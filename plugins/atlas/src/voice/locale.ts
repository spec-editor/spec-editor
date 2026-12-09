import type {Command} from './commands';

export interface Phrase {
  /** Anchored, case-insensitive pattern; capture 1 is a dynamic title or ID. */
  pattern:string;
  id?:string;
  value?:string;
  offset?:1|-1;
}
export interface VoiceLocale {
  id:string;
  label:string;
  default?:boolean;
  commands:Record<Command['kind'],readonly Phrase[]>;
  numberWords:Record<string,string>;
  examples:readonly {utterance:string;command:Command}[];
  spokenIds:readonly {utterance:string;id:string}[];
  /** Indexed by the visible follow-up choice, starting at zero. */
  confirmations:readonly string[];
  confirmationExamples:readonly string[];
}
