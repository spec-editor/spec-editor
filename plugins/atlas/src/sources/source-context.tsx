import {createContext,useContext} from 'react';
import type {KnowledgeSource} from './knowledge-source';
export const KnowledgeSourceContext=createContext<KnowledgeSource|null>(null);
export function useKnowledgeSource(){const source=useContext(KnowledgeSourceContext);if(!source)throw new Error('KnowledgeCanvas requires a data source');return source;}
