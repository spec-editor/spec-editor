import {expect,test} from 'vitest';
import {projectionInputs} from './projection-inputs';
test('projection inputs whitelist notation data and read only current ER keys',()=>{
  expect(projectionInputs({data_type:'uuid',required:false,unknown:'large detail'}, {er:{primaryKey:false,foreignKey:true},primary_key:true,foreign_key:false})).toEqual({data_type:'uuid',required:false,primaryKey:false,foreignKey:true});
  expect(projectionInputs({}, {primary_key:true,foreign_key:true})).toEqual({});
  expect(projectionInputs({}, {er:{primaryKey:'true',foreignKey:null},primary_key:true,foreign_key:true})).toEqual({});
  expect(projectionInputs({})).toEqual({});
});
