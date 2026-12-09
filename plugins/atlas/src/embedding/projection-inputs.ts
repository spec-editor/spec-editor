import type {EmbeddingElement,ElementDetail} from '../contracts';
import type {ProjectionInputs} from '../generated/ProjectionInputs';
export const projectionKeys=['operations','data_type','required','unique','table_name','change_request'] as const;
/** @implements REQ-010: read ER keys only from their current schema. */
export function projectionInputs(attributes:Record<string,unknown>,frontmatter:Record<string,unknown>={}):ProjectionInputs {
  const projection:Record<string,unknown>={};
  for(const key of projectionKeys)if(attributes[key]!=null)projection[key]=attributes[key];
  const er=frontmatter.er as Record<string,unknown>|undefined;
  for(const key of ['primaryKey','foreignKey']){const value=er?.[key];if(typeof value==='boolean')projection[key]=value;}
  return projection as ProjectionInputs;
}
export function projectionData(detail:ElementDetail):EmbeddingElement {return {id:detail.element.id,projection:projectionInputs(detail.attributes as Record<string,unknown>,detail.frontmatter as Record<string,unknown>)};}
